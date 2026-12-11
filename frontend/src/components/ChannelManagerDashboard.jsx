import { interfaceLabel } from '@/utils/interfaceLabel';
import React, { useState, useEffect } from 'react';
import axios from 'axios';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Globe, TrendingUp, TrendingDown, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';

const ChannelManagerDashboard = () => {
  const { t } = useTranslation();
  const [overview, setOverview] = useState(null);
  const [rateComparison, setRateComparison] = useState(null);
  const [revenueByChannel, setRevenueByChannel] = useState(null);
  const [loading, setLoading] = useState(true);
  const money = (amount, currency) => formatCurrency(amount, currency || overview?.currency || cachedTenantCurrency());

  useEffect(() => {
    loadData();
  }, []);

  const loadData = async () => {
    try {
      const [overviewRes, ratesRes, revenueRes] = await Promise.all([
        axios.get('/channel-manager/overview'),
        axios.get('/channel-manager/rate-comparison'),
        axios.get('/channel-manager/revenue-by-channel')
      ]);
      
      setOverview(overviewRes.data);
      setRateComparison(ratesRes.data);
      setRevenueByChannel(revenueRes.data);
    } catch (error) {
      console.error('Failed to load channel manager data:', error);
      toast.error('Veri yüklenemedi');
    } finally {
      setLoading(false);
    }
  };

  if (loading || !overview) {
    return <div className="text-center py-4">{t('cm.components_ChannelManagerDashboard.yukleniyor')}</div>;
  }

  const getChannelLogo = (channel) => {
    const logos = {
      booking_com: 'BC',
      expedia: 'EX',
      airbnb: 'AB',
      direct: ''
    };
    return logos[channel] || 'CH';
  };

  return (
    <div className="space-y-4">
      {/* Overview */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center justify-between text-lg">
            <span className="flex items-center">
              <Globe className="w-5 h-5 mr-2" />
              {interfaceLabel("interfaceCopy.ChannelManager", "Channel Manager")}
            </span>
            <Button size="sm" variant="ghost" onClick={loadData}>
              <RefreshCw className="w-4 h-4" />
            </Button>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-2 gap-3 mb-4">
            <div className="text-center p-3 bg-blue-50 rounded-lg">
              <div className="text-2xl font-bold text-blue-600">
                {overview.summary.total_bookings_today}
              </div>
              <div className="text-xs text-gray-600">{t('cm.components_ChannelManagerDashboard.bugunku_rezervasyon')}</div>
            </div>
            <div className="text-center p-3 bg-green-50 rounded-lg">
              <div className="text-2xl font-bold text-green-600">
                {money(overview.summary.total_revenue_today, overview.summary.currency)}
              </div>
              <div className="text-xs text-gray-600">{t('cm.components_ChannelManagerDashboard.bugunku_gelir')}</div>
            </div>
          </div>

          {/* Channels */}
          <div className="space-y-2">
            {Object.entries(overview.channels).map(([key, channel]) => (
              <div key={key} className="p-3 bg-gray-50 rounded-lg">
                <div className="flex items-center justify-between">
                  <div className="flex items-center space-x-3">
                    <span className="text-2xl">{getChannelLogo(key)}</span>
                    <div>
                      <div className="font-medium text-sm">{channel.name}</div>
                      <div className="text-xs text-gray-500">
                        {channel.bookings_today} rezervasyon • {money(channel.revenue_today, channel.currency)}
                      </div>
                    </div>
                  </div>
                  <Badge className={channel.status === 'connected' ? 'bg-green-500' : 'bg-gray-500'}>
                    {channel.status}
                  </Badge>
                </div>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      {/* Rate Comparison */}
      {rateComparison && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">{t('cm.components_ChannelManagerDashboard.fiyat_karsilastirma')}</CardTitle>
          </CardHeader>
          <CardContent>
            {rateComparison.data_available === false ? (
              <p className="text-sm text-gray-500 py-4 text-center">
                {rateComparison.message ||
                  'Fiyat karşılaştırma verisi mevcut değil.'}
              </p>
            ) : (
              <>
                <div className="space-y-2">
                  {Object.entries(rateComparison.channels).map(([key, data]) => (
                    <div key={key} className="flex items-center justify-between p-2 bg-gray-50 rounded">
                      <span className="text-sm">{key}</span>
                      <div className="flex items-center space-x-2">
                        <span className="font-bold">{money(data.rate, data.currency)}</span>
                        <Badge variant="outline" className="text-xs">
                          #{data.rank}
                        </Badge>
                      </div>
                    </div>
                  ))}
                </div>

                <div className="mt-4 p-3 bg-blue-50 rounded-lg">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium">{t('cm.components_ChannelManagerDashboard.sizin_fiyatiniz')}</span>
                    <span className="text-lg font-bold text-blue-600">
                      {money(rateComparison.your_rate, rateComparison.currency)}
                    </span>
                  </div>
                  <div className="flex items-center justify-between mt-2">
                    <span className="text-xs text-gray-600">{t('cm.components_ChannelManagerDashboard.oneri')}</span>
                    <div className="flex items-center space-x-1">
                      {rateComparison.recommendation === 'increase' ? (
                        <TrendingUp className="w-4 h-4 text-green-500" />
                      ) : (
                        <TrendingDown className="w-4 h-4 text-red-500" />
                      )}
                      <span className="text-sm font-medium">
                        {money(rateComparison.suggested_rate, rateComparison.currency)}
                      </span>
                    </div>
                  </div>
                </div>
              </>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
};

export default ChannelManagerDashboard;
