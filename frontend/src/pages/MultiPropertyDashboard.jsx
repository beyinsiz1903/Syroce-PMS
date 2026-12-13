import { interfaceLabel } from '@/utils/interfaceLabel';
import React, { useState, useEffect } from 'react';
import axios from 'axios';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Building2, TrendingUp, DollarSign, Users, Calendar } from 'lucide-react';
import { Bar } from 'react-chartjs-2';
import {
  Chart as ChartJS,
  CategoryScale,
  LinearScale,
  BarElement,
  Title,
  Tooltip,
  Legend
} from 'chart.js';
import { useTranslation } from 'react-i18next';
import { cachedTenantCurrency } from '@/lib/currency';
import { formatCurrencyBreakdown } from '@/lib/reportCurrency';

ChartJS.register(
  CategoryScale,
  LinearScale,
  BarElement,
  Title,
  Tooltip,
  Legend
);

const MultiPropertyDashboard = () => {
  const { t } = useTranslation();
  const [properties, setProperties] = useState([]);
  const [selectedProperty, setSelectedProperty] = useState('all');
  const [dashboardData, setDashboardData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    axios.get('/multi-property/properties', { signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setProperties(data.properties || []); })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setLoadError('');
    const params = selectedProperty !== 'all' ? { property_id: selectedProperty } : {};
    axios.get('/multi-property/dashboard', { params, signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setDashboardData(data); })
      .catch(error => {
        if (!controller.signal.aborted) setLoadError(error.response?.status === 403 ? 'noAccess' : 'unavailable');
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [selectedProperty]);

  if (loading) {
    return (
      <div className="flex items-center justify-center h-screen">
        <div className="animate-spin rounded-full h-16 w-16 border-b-2 border-blue-600"></div>
      </div>
    );
  }

  if (loadError) {
    return <p role="alert" className="p-6 text-sm text-destructive">{t(`chainCollections.${loadError}`)}</p>;
  }

  const rows = dashboardData?.properties || [];
  const options = properties.length ? properties : rows;
  const summary = dashboardData?.summary;
  const datesAligned = dashboardData?.business_dates_aligned !== false;
  const chartData = {
    labels: rows.map(row => row.property_name),
    datasets: [{
      label: t('reports.occupancyRate'),
      data: rows.map(row => row.occupancy_pct),
      backgroundColor: 'rgba(16, 185, 129, 0.8)',
    }],
  };

  return (
    <div className="p-6 space-y-6">
      <div className="flex flex-wrap justify-between items-center gap-3">
        <div>
          <h1 className="text-3xl font-bold">{t('dashboard.multiProperty')}</h1>
          <p className="text-gray-600">{t('dashboard.multiPropertyDesc')}</p>
        </div>
        <div className="w-full sm:w-64">
          <Select value={selectedProperty} onValueChange={setSelectedProperty}>
            <SelectTrigger>
              <SelectValue placeholder={t('common.property')} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t('common.all')}</SelectItem>
              {options.map(prop => (
                <SelectItem key={prop.property_id} value={prop.property_id}>{prop.property_name}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      {!datesAligned && <p role="status" className="rounded-lg border p-3 text-sm">{t('chainCollections.mixedDates')}</p>}

      {/* KPI Cards */}
      <div className="grid grid-cols-1 md:grid-cols-5 gap-4">
        <Card>
          <CardContent className="pt-6">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-sm text-gray-600">{t('common.property')}</p>
                <p className="text-3xl font-bold">{summary?.total_properties ?? rows.length}</p>
              </div>
              <Building2 className="w-8 h-8 text-indigo-500" />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="pt-6">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-sm text-gray-600">{t('chainCollections.dailyCollection')}</p>
                <p className="text-xl font-bold">
                  {datesAligned
                    ? formatCurrencyBreakdown(summary?.total_revenue_by_currency, summary?.total_revenue, cachedTenantCurrency())
                    : '—'}
                </p>
              </div>
              <DollarSign className="w-8 h-8 text-green-500" />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="pt-6">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-sm text-gray-600">{t('reports.occupancyRate')}</p>
                <p className="text-3xl font-bold">{(summary?.avg_occupancy || 0).toFixed(1)}%</p>
              </div>
              <TrendingUp className="w-8 h-8 text-blue-500" />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="pt-6">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-sm text-gray-600">{t('dashboard.totalGuests')}</p>
                <p className="text-3xl font-bold">{summary?.total_guests || 0}</p>
              </div>
              <Users className="w-8 h-8 text-amber-500" />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="pt-6">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-sm text-gray-600">{t('dashboard.totalRooms')}</p>
                <p className="text-3xl font-bold">{summary?.total_rooms || 0}</p>
              </div>
              <Calendar className="w-8 h-8 text-cyan-500" />
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Performance Chart */}
      <Card>
        <CardHeader>
          <CardTitle>{t('dashboard.multiProperty')} {interfaceLabel("reports.comparisonReports", "Comparison")}</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="h-96">
            <Bar
              data={chartData}
              options={{
                responsive: true,
                maintainAspectRatio: false
              }}
            />
          </div>
        </CardContent>
      </Card>

      {/* Properties Grid */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {rows.map((property) => (
          <Card key={property.property_id} className="hover:shadow-lg transition">
            <CardHeader>
              <div className="flex items-center gap-2">
                <Building2 className="w-5 h-5 text-indigo-500" />
                <CardTitle className="text-lg">{property.property_name}</CardTitle>
              </div>
            </CardHeader>
            <CardContent>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between">
                  <span className="text-gray-600">{t('chainCollections.location')}</span>
                  <span className="font-semibold">{property.location || '—'}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-600">{t('chainCollections.rooms')}</span>
                  <span className="font-semibold">{property.total_rooms}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-600">{t('reports.occupancyRate')}</span>
                  <span className="font-semibold">{property.occupancy_pct}%</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-600">{t('chainCollections.dailyCollection')}</span>
                  <span className="font-semibold text-right">
                    {formatCurrencyBreakdown(
                      property.today_revenue_by_currency,
                      property.today_revenue,
                      property.currency || cachedTenantCurrency(),
                    )}
                  </span>
                </div>
                <div className="flex justify-between gap-2">
                  <span className="text-muted-foreground">{t('chainCollections.businessDate')}</span>
                  <time dateTime={property.business_date}>{property.business_date || '—'}</time>
                </div>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
};

export default MultiPropertyDashboard;
