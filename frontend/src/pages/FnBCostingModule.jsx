import FnbProductionStock from '@/components/FnbProductionStock';
import { useTranslation } from 'react-i18next';
import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw, FileText, Wallet, CheckCircle, AlertCircle, TrendingUp, TrendingDown, BookOpen, BarChart } from 'lucide-react';
import axios from 'axios';
import { formatCurrency, cachedTenantCurrency } from '@/lib/currency';

const money = (amount) => formatCurrency(amount, cachedTenantCurrency());

const isoDay = (date) => [
  date.getFullYear(),
  String(date.getMonth() + 1).padStart(2, '0'),
  String(date.getDate()).padStart(2, '0')
].join('-');

const defaultPeriod = (businessDate) => {
  const end = businessDate ? new Date(businessDate + "T12:00:00") : new Date();
  const start = new Date(end);
  start.setDate(start.getDate() - 6);
  return { start: isoDay(start), end: isoDay(end) };
};

const emptyVariance = () => ({
  ...defaultPeriod(),
  theoretical_cost: 0,
  actual_cost: 0,
  variance_amount: 0,
  details: []
});

const normalizeVariance = (data) => ({
  start: data?.period?.start || defaultPeriod().start,
  end: data?.period?.end || defaultPeriod().end,
  outlet_id: data?.outlet_id || '',
  theoretical_cost: Number(data?.totals?.theoretical_cost || 0),
  actual_cost: Number(data?.totals?.actual_cost || 0),
  variance_amount: Number(data?.totals?.variance_cost || 0),
  missingCosts: (data?.rows || []).some(row => row.cost_known === false),
  hasConsumption: (data?.rows || []).some(row => row.actual_qty > 0),
  unmatched: Number(data?.totals?.unmatched_order_lines || 0),
  details: (data?.rows || []).map((row) => ({
    name: row.name,
    unit: row.unit,
    theoretical: row.theoretical_qty,
    actual: row.actual_qty,
    variance: row.variance_qty,
    cost_impact: row.variance_cost
  }))
});

export default function FnBCostingModule() {
  const { t } = useTranslation();
  const [activeTab, setActiveTab] = useState(0);
  const [loading, setLoading] = useState(false);
  
  const [variance, setVariance] = useState(emptyVariance);
  const [recipes, setRecipes] = useState([]);
  const [outlets, setOutlets] = useState([]);
  const [filter, setFilter] = useState(null);
  
  const [postDialog, setPostDialog] = useState(false);
  const [posting, setPosting] = useState(false);
  const [alertMsg, setAlertMsg] = useState(null);

  const fetchData = useCallback(async requested => {
    try {
      setLoading(true);
      let period = requested;
      if (!period) {
        const [hotel, list] = await Promise.all([
          axios.get('/night-audit/business-date').catch(() => ({ data: {} })),
          axios.get('/pos/outlets').catch(() => ({ data: {} })),
        ]);
        period = defaultPeriod(hotel.data?.business_date?.slice(0, 10));
        setOutlets(Array.isArray(list.data) ? list.data : list.data?.outlets || []);
        setFilter(period);
      }
      const [varianceResponse, recipesResponse] = await Promise.all([
        axios.get('/fnb-cost/variance', { params: period }),
        axios.get('/fnb-cost/recipes')
      ]);
      setVariance(normalizeVariance(varianceResponse.data));
      setRecipes(recipesResponse.data?.recipes || []);
    } catch (err) {
      setAlertMsg({ type: 'error', text: err.response?.data?.detail || 'F&B maliyet verileri yüklenemedi.' });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const handlePostCost = async () => {
    try {
      setPosting(true);
      const res = await axios.post('/fnb-cost/post-to-gl', null, {
        params: { start: variance.start, end: variance.end, ...(variance.outlet_id && { outlet_id: variance.outlet_id }), expected_cost: postingAmount }
      });
      setAlertMsg({ type: 'success', text: res.data.message || 'Maliyet Yevmiye Fişi (740/150) başarıyla kesildi.' });
      setPostDialog(false);
    } catch (err) {
      setAlertMsg({ type: 'error', text: err.response?.data?.detail || 'Muhasebeye aktarım başarısız oldu.' });
    } finally {
      setPosting(false);
    }
  };

  const postingBasis = variance.hasConsumption ? 'Fiilî stok çıkışı' : 'Reçeteden hesaplanan teorik tüketim';
  const postingAmount = variance.hasConsumption ? variance.actual_cost : variance.theoretical_cost;
  const displayedFilter = filter && filter.start === variance.start && filter.end === variance.end && (filter.outlet_id || '') === variance.outlet_id;
  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      <div className="flex justify-between items-center">
        <h1 className="text-2xl font-bold text-gray-900">F&B Maliyet ve Reçete (Costing)</h1>
        {activeTab === 0 && (
          <button 
            onClick={() => fetchData(filter)}
            disabled={loading || (filter && (!filter.start || !filter.end || filter.start > filter.end))}
            className="flex items-center gap-2 px-4 py-2 bg-blue-600 text-white rounded-md hover:bg-blue-700 disabled:opacity-50"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            Analizi Yenile
          </button>
        )}
      </div>

      {activeTab === 0 && filter && <div className="flex flex-wrap items-end gap-3">
        <label>Başlangıç <input type="date" value={filter.start} disabled={loading} max={filter.end}
          onChange={event => setFilter({ ...filter, start: event.target.value })} /></label>
        <label>Bitiş <input type="date" value={filter.end} disabled={loading} min={filter.start}
          onChange={event => setFilter({ ...filter, end: event.target.value })} /></label>
        <label>Satış noktası <select value={filter.outlet_id || ''} disabled={loading}
          onChange={event => setFilter({ ...filter, outlet_id: event.target.value || undefined })}>
          <option value="">Tüm satış noktaları</option>
          {outlets.map(outlet => <option key={outlet.id} value={outlet.id}>{outlet.outlet_name}</option>)}
        </select></label>
        {!displayedFilter && <span>Seçimi uygulamak için Analizi Yenile düğmesini kullanın.</span>}
      </div>}
      {alertMsg && (
        <div className={`p-4 rounded-md flex items-center justify-between ${alertMsg.type === 'success' ? 'bg-green-50 text-green-800 border border-green-200' : 'bg-red-50 text-red-800 border border-red-200'}`}>
          <div className="flex items-center gap-2">
            {alertMsg.type === 'error' ? <AlertCircle className="w-5 h-5" /> : <CheckCircle className="w-5 h-5" />}
            <span>{alertMsg.text}</span>
          </div>
          <button onClick={() => setAlertMsg(null)} className="text-gray-500 hover:text-gray-700">✕</button>
        </div>
      )}

      {/* Tabs */}
      <div className="flex flex-wrap border-b border-gray-200 gap-6">
        <button
          onClick={() => setActiveTab(0)}
          className={`pb-3 text-sm font-medium flex items-center gap-2 border-b-2 transition-colors ${activeTab === 0 ? 'border-blue-600 text-blue-600' : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'}`}
        >
          <BarChart className="w-4 h-4" />
          Teorik vs Gerçek Maliyet (Variance)
        </button>
        <button
          onClick={() => setActiveTab(1)}
          className={`pb-3 text-sm font-medium flex items-center gap-2 border-b-2 transition-colors ${activeTab === 1 ? 'border-blue-600 text-blue-600' : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'}`}
        >
          <BookOpen className="w-4 h-4" />
          Ürün Reçeteleri (Recipes)
        </button>
        <button type="button" aria-pressed={activeTab === 2} onClick={() => setActiveTab(2)}
          className="pb-3 text-sm font-medium">{t('posContinuity.productionTitle')}</button>
      </div>

      {activeTab === 2 && <FnbProductionStock recipes={recipes} outlets={outlets} />}

      {activeTab === 0 && (
        <div className="space-y-6">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
            <div className="bg-white border rounded-lg p-5 shadow-sm">
              <div className="text-sm text-gray-500 mb-1">Teorik Maliyet (Sistem)</div>
              <p className="text-xs text-slate-600">{variance.start} – {variance.end}</p>
              {variance.missingCosts && <p role="alert">Eksik stok birim maliyetleri var.</p>}
              <div className="text-2xl font-bold text-gray-900">{money(variance.theoretical_cost)}</div>
            </div>
            <div className="bg-white border rounded-lg p-5 shadow-sm">
              <div className="text-sm text-gray-500 mb-1">Gerçekleşen Maliyet (Sayım)</div>
              <div className="text-2xl font-bold text-gray-900">{money(variance.actual_cost)}</div>
            </div>
            <div className={`border rounded-lg p-5 shadow-sm ${variance.variance_amount > 0 ? 'bg-red-50 border-red-200' : 'bg-green-50 border-green-200'}`}>
              <div className={`text-sm mb-1 ${variance.variance_amount > 0 ? 'text-red-600' : 'text-green-600'}`}>
                {variance.variance_amount > 0 ? 'Maliyet Aşımı (Zarar)' : 'Maliyet Tasarrufu (Kâr)'}
              </div>
              <div className={`text-2xl font-bold flex items-center gap-2 ${variance.variance_amount > 0 ? 'text-red-700' : 'text-green-700'}`}>
                {variance.variance_amount > 0 ? <TrendingUp className="w-6 h-6" /> : <TrendingDown className="w-6 h-6" />}
                {money(Math.abs(variance.variance_amount))}
              </div>
            </div>
          </div>

          <div className="bg-white border rounded-lg shadow-sm">
            <div className="p-4 border-b flex justify-between items-center bg-gray-50 rounded-t-lg">
              <h2 className="text-lg font-bold text-gray-800">Kalem Bazlı Maliyet Sapmaları</h2>
              <button 
                onClick={() => setPostDialog(true)}
                disabled={loading || !displayedFilter || variance.missingCosts || !postingAmount || (!variance.hasConsumption && variance.unmatched > 0)}
                className="flex items-center gap-2 px-4 py-2 bg-indigo-600 text-white rounded-md hover:bg-indigo-700 text-sm font-medium"
              >
                <Wallet className="w-4 h-4" />
                Satılan Malın Maliyetini (SMM) Muhasebeleştir
              </button>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead className="bg-gray-50 border-b">
                  <tr>
                    <th className="p-3 text-sm font-semibold text-gray-600">Ürün Adı</th>
                    <th className="p-3 text-sm font-semibold text-gray-600">Birim</th>
                    <th className="p-3 text-sm font-semibold text-gray-600 text-right">Teorik Tüketim</th>
                    <th className="p-3 text-sm font-semibold text-gray-600 text-right">Gerçek Tüketim</th>
                    <th className="p-3 text-sm font-semibold text-gray-600 text-right">Fark (Miktar)</th>
                    <th className="p-3 text-sm font-semibold text-gray-600 text-right">Maliyet Etkisi</th>
                  </tr>
                </thead>
                <tbody className="divide-y text-sm">
                  {(variance.details || []).map((item, index) => (
                    <tr key={index} className="hover:bg-gray-50">
                      <td className="p-3 font-medium text-gray-900">{item.name}</td>
                      <td className="p-3 text-gray-500">{item.unit}</td>
                      <td className="p-3 text-right">{item.theoretical}</td>
                      <td className="p-3 text-right">{item.actual}</td>
                      <td className="p-3 text-right">
                        <span className={`px-2 py-1 rounded text-xs font-medium ${item.variance > 0 ? 'bg-red-100 text-red-800' : 'bg-green-100 text-green-800'}`}>
                          {item.variance > 0 ? '+' : ''}{item.variance}
                        </span>
                      </td>
                      <td className={`p-3 text-right font-medium ${item.cost_impact > 0 ? 'text-red-600' : 'text-green-600'}`}>
                        {item.cost_impact > 0 ? '+' : ''}{money(item.cost_impact)}
                      </td>
                    </tr>
                  ))}
                  {(!variance.details || variance.details.length === 0) && (
                    <tr>
                      <td colSpan="6" className="p-6 text-center text-gray-500">Veri bulunamadı.</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {activeTab === 1 && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
          {recipes.map(recipe => (
            <div key={recipe.id} className="bg-white border rounded-lg shadow-sm">
              <div className="p-4 border-b flex items-center gap-2 bg-gray-50 rounded-t-lg">
                <FileText className="w-5 h-5 text-indigo-600" />
                <div>
                  <h3 className="font-bold text-gray-900">{recipe.menu_item_name}</h3>
                  <span className="text-xs text-gray-500">Verim: {recipe.yield_portions} Porsiyon</span>
                </div>
              </div>
              <ul className="divide-y p-0 text-sm">
                {recipe.ingredients.map((ing, i) => (
                  <li key={i} className="flex justify-between items-center p-3 hover:bg-gray-50 transition-colors">
                    <span className="text-gray-800">{ing.name}</span>
                    <span className="font-medium text-indigo-700 bg-indigo-50 px-2 py-1 rounded border border-indigo-100">
                      {ing.quantity} {ing.unit}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
          {recipes.length === 0 && (
            <div className="col-span-full p-8 text-center text-gray-500 border rounded-lg bg-white">
              Kayıtlı reçete bulunamadı.
            </div>
          )}
        </div>
      )}

      {/* Confirmation Dialog */}
      {postDialog && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black bg-opacity-50">
          <div className="bg-white rounded-lg shadow-lg w-full max-w-md overflow-hidden">
            <div className="p-4 border-b">
              <h3 className="text-lg font-bold">Maliyetleri Muhasebeleştir</h3>
            </div>
            <div className="p-4">
              <p className="mb-4 text-sm text-gray-700">
                {postingBasis} ({variance.start} – {variance.end})
                <strong> {money(postingAmount)}</strong>.
                Bu tutarı Genel Muhasebe sistemine (Satılan Malın Maliyeti / 740 & 150) aktarmak istiyor musunuz?
              </p>
              <div className="bg-indigo-50 border border-indigo-200 text-indigo-800 p-3 rounded text-sm flex gap-2">
                <AlertCircle className="w-5 h-5 shrink-0" />
                <p>{outlets.find(outlet => outlet.id === variance.outlet_id)?.outlet_name || 'Tüm satış noktaları'}</p>
              </div>
            </div>
            <div className="p-4 border-t flex justify-end gap-2 bg-gray-50">
              <button 
                onClick={() => setPostDialog(false)} 
                disabled={posting}
                className="px-4 py-2 bg-white border rounded hover:bg-gray-100 disabled:opacity-50"
              >
                İptal
              </button>
              <button 
                onClick={handlePostCost} 
                disabled={posting}
                className="px-4 py-2 bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 flex items-center gap-2"
              >
                {posting ? <RefreshCw className="w-4 h-4 animate-spin" /> : 'Muhasebeye Gönder'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
