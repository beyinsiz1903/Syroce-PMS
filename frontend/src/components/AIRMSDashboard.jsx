import { interfaceLabel } from '@/utils/interfaceLabel';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { useState, useEffect } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer } from 'recharts';
const API_URL = import.meta.env.VITE_BACKEND_URL || '';
const AIRMSDashboard = () => {
  const { t } = useTranslation();
  const [competitorRates, setCompetitorRates] = useState([]);
  const [competitorMsg, setCompetitorMsg] = useState(null);
  const [demandForecast, setDemandForecast] = useState([]);
  const [elasticity, setElasticity] = useState(null);
  const [marketCompression, setMarketCompression] = useState(null);
  const [pricingPreview, setPricingPreview] = useState(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    fetchMarketCompression();
  }, []);
  const scrapeCompetitorRates = async () => {
    setLoading(true);
    try {
      const response = await axios.post(`/rms/ai-pricing/competitor-scrape`, {
        competitors: ['Competitor A', 'Competitor B', 'Competitor C'],
        room_types: ['Standard', 'Deluxe']
      }, {
        params: {
          date: new Date().toISOString().split('T')[0]
        },
        headers: {}
      });
      setCompetitorRates(response.data.competitor_rates || []);
      setCompetitorMsg(response.data.data_available === false ? response.data.message || t('ai.rms.competitorSourceNotConfigured') : null);
    } catch (error) {
      console.error('Error scraping competitor rates:', error);
      setCompetitorRates([]);
      setCompetitorMsg(error.response?.data?.detail || error.response?.data?.message || t('ai.rms.competitorSourceNotConfigured'));
    } finally {
      setLoading(false);
    }
  };
  const calculateElasticity = async () => {
    setLoading(true);
    try {
      const response = await axios.post(`/rms/ai-pricing/calculate-elasticity`, null, {
        params: {
          room_type: 'Standard',
          analysis_days: 90
        },
        headers: {}
      });
      setElasticity(response.data);
    } catch (error) {
      console.error('Error calculating elasticity:', error);
      setElasticity({
        data_available: false,
        message: error.response?.data?.detail || error.response?.data?.message || t('ai.rms.elasticityNotCalculated')
      });
    } finally {
      setLoading(false);
    }
  };
  const fetchMarketCompression = async () => {
    try {
      const response = await axios.get(`/rms/market-compression`, {
        headers: {}
      });
      setMarketCompression(response.data);
    } catch (error) {
      console.error('Error fetching market compression:', error);
    }
  };
  const previewRates = async () => {
    setLoading(true);
    try {
      const today = new Date();
      const endDate = new Date(today);
      endDate.setDate(endDate.getDate() + 30);
      const response = await axios.post(`/rms/ai-pricing/auto-publish-rates`, null, {
        params: {
          start_date: today.toISOString().split('T')[0],
          end_date: endDate.toISOString().split('T')[0],
          strategy: 'revenue_optimization',
          // Bu panel sadece karar desteği sunar. Kalıcı fiyat yayını, açıkça
          // adlandırılmış ve ayrı onaylı iş akışından yapılmalıdır.
          dry_run: true,
        },
        headers: {}
      });
      if (response.data.data_available === false || response.data.success === false) {
        toast.error(displayErrorMessage(response.data.message || t('ai.rms.publishErrorNoData')));
      } else {
        setPricingPreview(response.data);
        toast.success(`${(response.data.published_rates || []).length} fiyat önerisi hazırlandı. Hiçbir fiyat yayınlanmadı.`);
      }
    } catch (error) {
      console.error('Error publishing rates:', error);
      toast.error(displayErrorMessage(error.response?.data?.detail || error.response?.data?.message || t('ai.rms.publishError')));
    } finally {
      setLoading(false);
    }
  };
  return <div className="p-6 bg-white overflow-hidden">
      <div className="flex flex-col lg:flex-row justify-between items-start lg:items-center gap-4 mb-6">
        <h1 className="text-3xl font-bold">{t('ai.rms.title')}</h1>
        <button onClick={previewRates} disabled={loading} className="px-6 py-3 bg-slate-900 text-white rounded-lg hover:bg-slate-800 disabled:opacity-50 font-semibold text-base inline-flex items-center gap-2">
          {loading ? 'Öneriler hesaplanıyor…' : 'Yapay zekâ fiyat önerilerini göster'}
        </button>
      </div>

      {pricingPreview && <section aria-live="polite" className="mb-6 rounded-lg border border-indigo-200 bg-indigo-50 p-4">
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h2 className="text-lg font-semibold text-indigo-950">Fiyat önerisi önizlemesi</h2>
              <p className="text-sm text-indigo-900">Bu sonuç yalnızca öneridir; hiçbir fiyat kaydedilmedi veya kanallara gönderilmedi.</p>
            </div>
            <span className="text-sm font-medium text-indigo-900">{pricingPreview.published_rates?.length || 0} tarih</span>
          </div>
          {pricingPreview.published_rates?.length > 0 && <div className="mt-3 max-h-52 overflow-y-auto rounded border border-indigo-100 bg-white">
              {pricingPreview.published_rates.map(rate => <div key={rate.date} className="grid grid-cols-3 gap-2 border-b border-indigo-50 px-3 py-2 text-sm last:border-b-0">
                  <span>{rate.date}</span>
                  <span>Doluluk %{rate.forecasted_occupancy}</span>
                  <strong className="text-right">{rate.recommended_rate}</strong>
                </div>)}
            </div>}
        </section>}

      {/* Market Compression */}
      {marketCompression && marketCompression.data_available === false && <div className="mb-6">
          <h2 className="text-xl font-semibold mb-4">{t('ai.rms.marketCompression')}</h2>
          <div className="bg-amber-50 border-l-4 border-amber-500 p-4 rounded mb-4">
            <p className="text-sm text-amber-900">
              {marketCompression.message || t('ai.rms.marketDataNotConfigured')}
            </p>
          </div>
          {marketCompression.events && marketCompression.events.length > 0 && <div className="bg-white border rounded-lg p-4">
              <p className="font-semibold mb-2">{t('ai.rms.cityEvents')}</p>
              <ul className="list-disc list-inside space-y-1">
                {marketCompression.events.map((ev, idx) => <li key={idx} className="text-sm">
                    {ev.name}{ev.impact ? ` (${ev.impact})` : ''}
                  </li>)}
              </ul>
            </div>}
        </div>}
      {marketCompression && marketCompression.data_available !== false && <div className="mb-6">
          <h2 className="text-xl font-semibold mb-4">{t('ai.rms.marketCompression')}</h2>
          <div className="grid grid-cols-3 gap-4 mb-4">
            <div className={`p-4 rounded-lg ${marketCompression.compression_score > 70 ? 'bg-red-50 border-red-200' : marketCompression.compression_score > 40 ? 'bg-yellow-50 border-yellow-200' : 'bg-green-50 border-green-200'} border-2`}>
              <div className="text-sm text-gray-600">{t('ai.rms.compressionScore')}</div>
              <div className={`text-3xl font-bold ${marketCompression.compression_score > 70 ? 'text-red-600' : marketCompression.compression_score > 40 ? 'text-yellow-600' : 'text-green-600'}`}>
                {marketCompression.compression_score}
              </div>
              <div className="text-sm font-medium mt-1">{marketCompression.compression_level}</div>
            </div>
            <div className="bg-blue-50 p-4 rounded-lg border-2 border-blue-200">
              <div className="text-sm text-gray-600">{t('ai.rms.cityOccupancy')}</div>
              <div className="text-3xl font-bold text-blue-600">{marketCompression.city_occupancy_estimate}</div>
            </div>
            <div className="bg-indigo-50 p-4 rounded-lg border-2 border-indigo-200">
              <div className="text-sm text-gray-600">{t('ai.rms.pricingOpportunity')}</div>
              <div className="text-3xl font-bold text-indigo-600">{marketCompression.pricing_opportunity_pct}%</div>
            </div>
          </div>
          <div className="bg-blue-100 border-l-4 border-blue-500 p-4 rounded">
            <p className="font-semibold text-blue-900">{marketCompression.recommendation}</p>
          </div>
        </div>}

      {/* Actions */}
      <div className="grid grid-cols-3 gap-4 mb-6">
        <button onClick={scrapeCompetitorRates} disabled={loading} className="p-4 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50">
          Rakip fiyatlarını getir
        </button>
        <button onClick={calculateElasticity} disabled={loading} className="p-4 bg-green-600 text-white rounded-lg hover:bg-green-700 disabled:opacity-50">
          Fiyat esnekliğini hesapla
        </button>
        <button onClick={fetchMarketCompression} disabled={loading} className="p-4 bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50">
          Talep yoğunluğunu yenile
        </button>
      </div>

      {/* Competitor Rates */}
      {competitorRates.length > 0 && <div className="mb-6">
          <h2 className="text-xl font-semibold mb-4">{t('ai.rms.competitorRateIntelligence')}</h2>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <thead>
                <tr className="bg-gray-100">
                  <th className="p-3 text-left">{t('ai.rms.competitor')}</th>
                  <th className="p-3 text-left">{t('ai.rms.roomType')}</th>
                  <th className="p-3 text-left">{t('ai.rms.rate')}</th>
                  <th className="p-3 text-left">{t('ai.rms.source')}</th>
                </tr>
              </thead>
              <tbody>
                {competitorRates.map((rate, idx) => <tr key={idx} className="border-b hover:bg-gray-50">
                    <td className="p-3 font-medium">{rate.competitor}</td>
                    <td className="p-3">{rate.room_type}</td>
                    <td className="p-3">
                      <span className="text-lg font-bold text-green-600">${rate.rate}</span>
                    </td>
                    <td className="p-3 text-gray-600">{rate.source}</td>
                  </tr>)}
              </tbody>
            </table>
          </div>
        </div>}

      {competitorMsg && <div className="mb-6 bg-amber-50 border-l-4 border-amber-500 p-4 rounded">
          <p className="text-sm text-amber-900">{competitorMsg}</p>
        </div>}

      {/* Price Elasticity */}
      {elasticity && elasticity.data_available === false && <div className="mb-6 bg-amber-50 border-l-4 border-amber-500 p-4 rounded">
          <p className="text-sm text-amber-900">
            {elasticity.message || t('ai.rms.notEnoughDataForElasticity')}
          </p>
        </div>}
      {elasticity && elasticity.data_available !== false && <div className="mb-6">
          <h2 className="text-xl font-semibold mb-4">{t('ai.rms.priceElasticity')}</h2>
          <div className="bg-white border rounded-lg p-6">
            <div className="grid grid-cols-2 gap-6 mb-4">
              <div>
                <div className="text-sm text-gray-600 mb-1">{t('ai.rms.elasticityCoefficient')}</div>
                <div className="text-3xl font-bold text-blue-600">{elasticity.elasticity_coefficient}</div>
                <div className="text-sm text-gray-600 mt-1">{elasticity.interpretation}</div>
                {typeof elasticity.fit_r2 === 'number' && <div className="text-xs text-gray-500 mt-1">
                    {t('ai.rms.fitR2')}: {elasticity.fit_r2} • {elasticity.bookings_analyzed} {t('ai.rms.bookings')}
                  </div>}
              </div>
              <div>
                <div className="text-sm text-gray-600 mb-1">{t('ai.rms.optimalPrice')}</div>
                <div className="text-3xl font-bold text-green-600">${elasticity.optimal_price_point}</div>
                <div className="text-sm text-green-600 mt-1">+{elasticity.expected_revenue_lift} {interfaceLabel("ai.rms.revenueLift", "revenue lift")}</div>
              </div>
            </div>
            <div className="bg-yellow-50 border-l-4 border-yellow-500 p-4 rounded">
              <p className="font-semibold mb-2">{t('ai.rms.recommendations')}</p>
              <ul className="list-disc list-inside space-y-1">
                {(elasticity.recommendations || []).map((rec, idx) => <li key={idx} className="text-sm">{rec}</li>)}
              </ul>
            </div>
          </div>
        </div>}
    </div>;
};
export default AIRMSDashboard;
