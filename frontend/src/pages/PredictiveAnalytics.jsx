import React, { useState, useEffect, useCallback, useRef } from 'react';
import api from '@/api/axios';
import MaybeLayout from '@/components/MaybeLayout';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { AlertTriangle, TrendingUp, Target, CheckCircle, Lightbulb, Activity, ChevronRight, HelpCircle } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import AITabs from '@/components/AITabs';
import { reservationLabel } from '@/utils/displayIdentifiers';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { formatCalendarDay } from '@/lib/calendarDay';
import { localIsoDate } from '@/hooks/useBusinessDate';
import { useRoomTypes } from '@/hooks/useRoomTypes';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';

const ALL_ROOM_TYPES = 'all';

const PredictiveAnalytics = ({ user, tenant, onLogout, embedded }) => {
  const { t } = useTranslation();
  const [noShowPredictions, setNoShowPredictions] = useState([]);
  const [demandForecast, setDemandForecast] = useState([]);
  const [selectedDate, setSelectedDate] = useState(localIsoDate);
  const [roomType, setRoomType] = useState(ALL_ROOM_TYPES);
  const { roomTypes } = useRoomTypes();
  const [loading, setLoading] = useState(false);
  const [predictionError, setPredictionError] = useState('');
  const [forecastError, setForecastError] = useState('');

  const loadPredictions = useCallback(async () => {
    setPredictionError('');
    try {
      const response = await api.get(`/predictions/no-shows?target_date=${selectedDate}`);
      setNoShowPredictions(response.data.predictions || []);
    } catch {
      console.error('Predictions yüklenemedi');
      setPredictionError('No-show risk verileri yüklenemedi. Sonuç varmış gibi değerlendirme yapılmadı.');
      return false;
    }
  }, [selectedDate]);

  const latestForecast = useRef(0);
  const loadDemandForecast = useCallback(async () => {
    const request = ++latestForecast.current;
    setForecastError('');
    try {
      const response = await api.get('/predictions/demand-forecast', {
        params: { days: 30, ...(roomType === ALL_ROOM_TYPES ? {} : { room_type: roomType }) },
      });
      if (request === latestForecast.current) setDemandForecast(response.data.daily_forecast || []);
    } catch {
      if (request !== latestForecast.current) return false;
      console.error('Demand forecast yüklenemedi');
      setForecastError('Talep tahmini yüklenemedi. Fiyat önerileri geçici olarak gösterilmiyor.');
      return false;
    }
  }, [roomType]);

  // Tablo 14 günü gösterir; öneri metni de aynı günlerden üretilir.
  const visibleForecast = demandForecast.slice(0, 14);
  const highDemandDays = visibleForecast.filter(day => ['high', 'very_high'].includes(day.demand_level));
  const priceLabel = day => day.recommended_price == null
    ? 'Taban fiyat girilmemiş'
    : formatCurrency(day.recommended_price, day.currency || tenant?.currency || cachedTenantCurrency());

  useEffect(() => {
    setLoading(true);
    Promise.allSettled([loadPredictions(), loadDemandForecast()]).finally(() => setLoading(false));
  }, [loadPredictions, loadDemandForecast]);

  const retryPredictions = async () => {
    setLoading(true);
    await loadPredictions();
    setLoading(false);
  };
  const retryForecast = async () => {
    setLoading(true);
    await loadDemandForecast();
    setLoading(false);
  };

  const RiskBadge = ({ level }) => {
    const colors = {
      high: 'bg-red-50 text-red-600 border-red-200',
      medium: 'bg-amber-50 text-amber-600 border-amber-200',
      low: 'bg-emerald-50 text-emerald-600 border-emerald-200'
    };
    const labels = { high: 'Yüksek', medium: 'Orta', low: 'Düşük' };
    return (
      <Badge className={`${colors[level]} border px-2 py-0.5 rounded-md text-xs font-semibold uppercase`}>
        {labels[level] || level}
      </Badge>
    );
  };

  return (
    <MaybeLayout embedded={embedded} user={user} tenant={tenant} onLogout={onLogout} currentModule="ai_revenue_autopilot">
      <div className="p-4 md:p-6 max-w-6xl mx-auto space-y-6 animate-in fade-in slide-in-from-bottom-4 duration-700">
        
        <AITabs />

        {/* Header Section */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="p-2.5 bg-indigo-50 text-indigo-600 rounded-lg">
              <Activity className="w-5 h-5" />
            </div>
            <div className="flex items-center gap-2">
              <div>
                <h1 className="text-xl font-semibold text-slate-900">Tahmine Dayalı Analiz</h1>
                <p className="text-sm text-slate-500">Yapay zeka destekli no-show riskleri ve talep öngörüleri</p>
              </div>
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button className="text-slate-400 hover:text-indigo-600 transition-colors cursor-help">
                      <HelpCircle className="w-5 h-5" />
                    </button>
                  </TooltipTrigger>
                  <TooltipContent className="max-w-xs bg-slate-900 text-slate-50 border-none p-3 shadow-xl">
                    <p className="text-sm font-semibold mb-1 text-indigo-300">Bu Sayfa Nasıl Çalışır?</p>
                    <p className="text-xs leading-relaxed text-slate-300">
                      Bu modül, veritabanınızdaki <strong>gerçek onaylı rezervasyonları</strong> tarayarak risk (OTA, ödeme tipi vb.) hesabı yapar. <br/><br/>Önümüzdeki 30 günün eldeki rezervasyonlarından <strong>Talep Tahmini</strong> oluşturur. Önerilen fiyatlar Dinamik Fiyatlandırma ekranıyla aynı kurallarla hesaplanır.
                    </p>
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
            </div>
          </div>
          <div className="flex items-center gap-3">
            <input
              type="date"
              value={selectedDate}
              onChange={(e) => setSelectedDate(e.target.value)}
              className="px-3 h-10 bg-white border border-slate-200 rounded-md focus:ring-1 focus:ring-indigo-500 focus:border-indigo-500 outline-none text-sm transition-all"
            />
          </div>
        </div>

        {/* Summary Stats */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <Card className="shadow-sm border-slate-200 bg-white/80 backdrop-blur-sm hover:shadow-md transition-all">
            <CardContent className="p-4 flex items-center justify-between">
              <div>
                <p className="text-[11px] font-medium text-slate-500 uppercase tracking-wider mb-1">Yüksek Risk No-show</p>
                <div className="flex items-baseline gap-2">
                  <p className="text-2xl font-bold text-slate-800">{predictionError ? '—' : noShowPredictions.filter(p => p.risk_level === 'high').length}</p>
                </div>
              </div>
              <div className="w-10 h-10 rounded-full bg-red-50 text-red-500 flex items-center justify-center ring-4 ring-white shadow-sm">
                <AlertTriangle className="w-4 h-4" />
              </div>
            </CardContent>
          </Card>
          
          <Card className="shadow-sm border-slate-200 bg-white/80 backdrop-blur-sm hover:shadow-md transition-all">
            <CardContent className="p-4 flex items-center justify-between">
              <div>
                <p className="text-[11px] font-medium text-slate-500 uppercase tracking-wider mb-1">Riskli Kayıtlar</p>
                <div className="flex items-baseline gap-2">
                  <p className="text-2xl font-bold text-slate-800">{predictionError ? '—' : noShowPredictions.length}</p>
                </div>
              </div>
              <div className="w-10 h-10 rounded-full bg-amber-50 text-amber-500 flex items-center justify-center ring-4 ring-white shadow-sm">
                <Target className="w-4 h-4" />
              </div>
            </CardContent>
          </Card>

          <Card className="shadow-sm border-slate-200 bg-white/80 backdrop-blur-sm hover:shadow-md transition-all">
            <CardContent className="p-4 flex items-center justify-between">
              <div>
                <p className="text-[11px] font-medium text-slate-500 uppercase tracking-wider mb-1">Yüksek Talep Günleri</p>
                <div className="flex items-baseline gap-2">
                  <p className="text-2xl font-bold text-slate-800">
                    {forecastError ? '—' : demandForecast.filter(f => ['high', 'very_high'].includes(f.demand_level)).length}
                  </p>
                </div>
              </div>
              <div className="w-10 h-10 rounded-full bg-blue-50 text-blue-500 flex items-center justify-center ring-4 ring-white shadow-sm">
                <TrendingUp className="w-4 h-4" />
              </div>
            </CardContent>
          </Card>

          <Card className="shadow-sm border-slate-200 bg-white/80 backdrop-blur-sm hover:shadow-md transition-all">
            <CardContent className="p-4 flex items-center justify-between">
              <div>
                <p className="text-[11px] font-medium text-slate-500 uppercase tracking-wider mb-1">Günlük Projeksiyon</p>
                <div className="flex items-baseline gap-2">
                  <p className="text-2xl font-bold text-slate-800">{forecastError ? '—' : demandForecast.length}</p>
                </div>
              </div>
              <div className="w-10 h-10 rounded-full bg-emerald-50 text-emerald-500 flex items-center justify-center ring-4 ring-white shadow-sm">
                <Activity className="w-4 h-4" />
              </div>
            </CardContent>
          </Card>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          
          {/* No-Show List */}
          <Card className="lg:col-span-1 shadow-sm border-slate-200 flex flex-col max-h-[600px]">
            <CardHeader className="pb-3 border-b border-slate-100 bg-slate-50/50">
              <CardTitle className="text-sm font-semibold text-slate-800 flex items-center gap-2">
                <AlertTriangle className="w-4 h-4 text-slate-500" />
                No-Show Riskleri
              </CardTitle>
            </CardHeader>
            <CardContent className="p-0 overflow-y-auto flex-1">
              {predictionError ? (
                <div className="py-10 px-5 text-center" role="alert">
                  <AlertTriangle className="w-7 h-7 text-red-500 mx-auto mb-3" />
                  <p className="text-sm text-red-800 mb-3">{predictionError}</p>
                  <Button variant="outline" size="sm" onClick={retryPredictions}>Tekrar Dene</Button>
                </div>
              ) : loading && noShowPredictions.length === 0 ? (
                <div className="py-12 text-center text-slate-400 text-sm">Tahminler yükleniyor...</div>
              ) : noShowPredictions.length === 0 ? (
                <div className="py-12 flex flex-col items-center justify-center text-center px-4">
                  <div className="p-3 bg-emerald-50 rounded-full mb-3">
                    <CheckCircle className="w-6 h-6 text-emerald-500" />
                  </div>
                  <p className="text-sm font-medium text-slate-700">Harika haber!</p>
                  <p className="text-xs text-slate-500 mt-1">Seçili gün için riskli no-show kaydı bulunamadı.</p>
                </div>
              ) : (
                <div className="divide-y divide-slate-100">
                  {noShowPredictions.map((pred, idx) => (
                    <div key={idx} className="p-4 hover:bg-slate-50 transition-colors">
                      <div className="flex items-start justify-between mb-2">
                        <div>
                          <p className="font-bold text-slate-800 text-sm">{reservationLabel(pred)}</p>
                          <p className="text-xs text-slate-500 mt-0.5">
                            Risk Skoru: <span className="font-medium text-slate-700">%{(pred.risk_score * 100).toFixed(0)}</span>
                          </p>
                        </div>
                        <RiskBadge level={pred.risk_level} />
                      </div>
                      
                      {pred.factors && pred.factors.length > 0 && (
                        <div className="flex flex-wrap gap-1.5 mt-2">
                          {pred.factors.map((factor, i) => (
                            <Badge key={i} variant="secondary" className="bg-white border-slate-200 text-slate-600 text-[10px] font-normal px-1.5 py-0">
                              {factor}
                            </Badge>
                          ))}
                        </div>
                      )}
                      
                      <div className="mt-3 flex items-start gap-2 bg-slate-50 p-2 rounded border border-slate-100">
                        <Lightbulb className="w-3.5 h-3.5 text-amber-500 shrink-0 mt-0.5" />
                        <p className="text-xs text-slate-600 leading-relaxed">
                          {pred.recommended_action || "Rezervasyonu kontrol edin veya misafirle iletişime geçin."}
                        </p>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          {/* Demand Forecast */}
          <Card className="lg:col-span-2 shadow-sm border-slate-200 flex flex-col">
            <CardHeader className="pb-3 border-b border-slate-100 bg-slate-50/50">
              <CardTitle className="text-sm font-semibold text-slate-800 flex items-center gap-2">
                <TrendingUp className="w-4 h-4 text-slate-500" />
                Talep Tahmini (önümüzdeki 14 gün)
              </CardTitle>
              <div className="flex flex-wrap items-center gap-2 pt-2">
                <Select value={roomType} onValueChange={setRoomType}>
                  <SelectTrigger className="h-9 w-56 bg-white border-slate-200" aria-label="Oda tipi">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={ALL_ROOM_TYPES}>Tüm oda tipleri (ortalama)</SelectItem>
                    {roomTypes.map(type => <SelectItem key={type} value={type}>{type}</SelectItem>)}
                  </SelectContent>
                </Select>
                <span className="text-xs text-slate-500">Önerilen fiyat, seçilen oda tipinin taban fiyatından hesaplanır.</span>
              </div>
            </CardHeader>
            <CardContent className="p-6">
              {forecastError ? (
                <div className="py-16 text-center" role="alert">
                  <AlertTriangle className="w-7 h-7 text-red-500 mx-auto mb-3" />
                  <p className="text-sm text-red-800 mb-3">{forecastError}</p>
                  <Button variant="outline" size="sm" onClick={retryForecast}>Tekrar Dene</Button>
                </div>
              ) : loading && demandForecast.length === 0 ? (
                <div className="py-20 text-center text-slate-400 text-sm">Talep grafiği yükleniyor...</div>
              ) : (
                <>
                  <div className="max-h-[400px] overflow-y-auto pr-2 custom-scrollbar">
                    <table className="w-full text-sm text-left">
                      <thead className="text-xs text-slate-500 bg-slate-50 sticky top-0 uppercase z-10 border-b border-slate-200">
                        <tr>
                          <th className="px-4 py-3 font-medium rounded-tl-lg">Tarih</th>
                          <th className="px-4 py-3 font-medium">Doluluk Tahmini</th>
                          <th className="px-4 py-3 font-medium">Risk / Talep</th>
                          <th className="px-4 py-3 font-medium text-right rounded-tr-lg">Önerilen Fiyat</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {visibleForecast.map(forecast => (
                          <tr key={forecast.date} className="hover:bg-slate-50/50 transition-colors group">
                            <td className="px-4 py-3 font-medium text-slate-700">
                              {formatCalendarDay(forecast.date)} <span className="text-slate-400 font-normal ml-1">{forecast.day_of_week}</span>
                            </td>
                            <td className="px-4 py-3">
                              <div className="flex items-center gap-2">
                                <div className="w-16 bg-slate-100 rounded-full h-1.5 overflow-hidden">
                                  <div 
                                    className={`h-1.5 rounded-full ${
                                      forecast.occupancy_forecast > 80 ? 'bg-indigo-500' : 
                                      forecast.occupancy_forecast > 50 ? 'bg-blue-400' : 'bg-slate-300'
                                    }`} 
                                    style={{ width: `${forecast.occupancy_forecast}%` }}
                                  />
                                </div>
                                <span className="text-xs font-semibold text-slate-600">%{forecast.occupancy_forecast}</span>
                              </div>
                            </td>
                            <td className="px-4 py-3">
                              <span className={`inline-flex items-center px-2 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider ${
                                forecast.demand_level === 'very_high' ? 'bg-red-50 text-red-600 border border-red-100' :
                                forecast.demand_level === 'high' ? 'bg-amber-50 text-amber-600 border border-amber-100' :
                                forecast.demand_level === 'medium' ? 'bg-blue-50 text-blue-600 border border-blue-100' :
                                'bg-slate-100 text-slate-500 border border-slate-200'
                              }`}>
                                {({ very_high: 'Çok yüksek', high: 'Yüksek', medium: 'Orta', low: 'Düşük' })[forecast.demand_level] || forecast.demand_level}
                              </span>
                            </td>
                            <td className="px-4 py-3 text-right">
                              <span className="font-semibold text-slate-800">{priceLabel(forecast)}</span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  
                  {demandForecast.length > 0 && <div className="mt-6 p-4 bg-blue-50 border border-blue-100 rounded-lg flex items-start gap-3">
                    <div className="mt-0.5 shrink-0 text-blue-500">
                      <Lightbulb className="w-5 h-5" />
                    </div>
                    <div>
                      <h4 className="text-xs font-bold text-blue-900 mb-1">Fiyatlandırma Önerisi</h4>
                      <p className="text-xs text-blue-800/80 leading-relaxed">
                        {highDemandDays.length > 0
                          ? <>Önümüzdeki 14 günde <strong>{highDemandDays.length}</strong> yüksek talep günü var: {highDemandDays.map(day => formatCalendarDay(day.date)).join(', ')}. Bu günler için tablodaki önerilen fiyatları değerlendirin.</>
                          : 'Önümüzdeki 14 günde yüksek talep günü görünmüyor; talep nedeniyle fiyat artışı önerilmiyor.'}
                      </p>
                    </div>
                  </div>}
                </>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </MaybeLayout>
  );
};

export default PredictiveAnalytics;
