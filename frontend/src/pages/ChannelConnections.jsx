import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import Layout from '@/components/MaybeLayout';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Switch } from '@/components/ui/switch';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog';
import { Network, CheckCircle, XCircle, RefreshCw, Link2, Unlink, Building2, ArrowDownUp, Loader2, Eye, EyeOff, Info, Wifi, WifiOff, MapPin, Layers, ExternalLink, Settings2, ShieldCheck, Clock, AlertTriangle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { confirmDialog } from '@/lib/dialogs';
const API = "";

export function buildChannelConnectionsRequestConfig(user) {
  const token = user?.token || user?.access_token;
  return token ? { headers: { Authorization: `Bearer ${token}` } } : {};
}

export function getChannelConnectionsErrorMessage(error, fallback = 'Bağlantı durumu alınamadı') {
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object') {
    return detail.error_code || detail.code || detail.error || detail.message || fallback;
  }
  return error?.message?.includes('Network') ? 'Sunucuya ulaşılamıyor' : fallback;
}

export function getChannelOperationalStatus(provider) {
  if (provider?.operational_status?.key) return provider.operational_status;
  if (!provider?.connected) return { key: 'setup_pending', label: 'Kurulum bekliyor', intent: 'neutral' };
  if (Number(provider.room_mappings_count || 0) === 0) return { key: 'mapping_required', label: 'Oda eşlemesi bekliyor', intent: 'warning' };
  if (!provider.auto_sync_reservations) return { key: 'sync_paused', label: 'Senkronizasyon kapalı', intent: 'warning' };
  if (!provider.last_sync_at) return { key: 'first_sync_pending', label: 'İlk senkronizasyon bekliyor', intent: 'warning' };
  return { key: 'production', label: 'Üretimde', intent: 'success' };
}

export default function ChannelConnections({
  user,
  tenant,
  onLogout,
  embedded = false
}) {
  const { t, i18n } = useTranslation();
  const [overview, setOverview] = useState(null);
  const [loading, setLoading] = useState(true);
  const [fetchError, setFetchError] = useState(null);
  const [connectDialog, setConnectDialog] = useState(null); // 'hotelrunner' | 'exely' | null
  const [connecting, setConnecting] = useState(false);
  const [testing, setTesting] = useState(null);
  const [disconnecting, setDisconnecting] = useState(null);
  const [showPassword, setShowPassword] = useState({});
  const isSuperAdmin = user?.role === 'super_admin' || Array.isArray(user?.roles) && user.roles.includes('super_admin');
  const [hrForm, setHrForm] = useState({
    token: '',
    hr_id: '',
    property_name: '',
    auto_sync_reservations: true,
    sync_interval_minutes: 15
  });
  const [exelyForm, setExelyForm] = useState({
    username: '',
    password: '',
    hotel_code: '',
    endpoint_url: '',
    property_name: '',
    currency: 'TRY',
    auto_sync_reservations: true,
    sync_interval_minutes: 15
  });
  const requestConfig = buildChannelConnectionsRequestConfig(user);
  const fetchOverview = useCallback(async ({
    silent = false
  } = {}) => {
    // Geçici ağ hatasında (backend cold-start, vite proxy ECONNREFUSED)
    // 3 deneme + exponential backoff (500ms, 1500ms, 4500ms). Gerçek 4xx
    // hemen kırılır. Mount sırasında (silent) toast yerine içerik banner'ı
    // gösterilir; kullanıcı tetiklediği Yenile'de toast da gösterilir.
    const tryOnce = () => axios.get(`/channel-manager/connections/overview`, requestConfig);
    const delays = [500, 1500, 4500];
    let lastErr = null;
    setLoading(true);
    setFetchError(null);
    for (let attempt = 0; attempt < delays.length; attempt += 1) {
      try {
        const resp = await tryOnce();
        setOverview(resp.data);
        setFetchError(null);
        setLoading(false);
        return;
      } catch (err) {
        lastErr = err;
        const status = err?.response?.status;
        if (status && status >= 400 && status < 500) break;
        if (attempt < delays.length - 1) {
          await new Promise(r => setTimeout(r, delays[attempt]));
        }
      }
    }
    console.error('[CM Connections] fetch failed after retries:', lastErr?.response?.status || 'NETWORK_ERROR');
    const detail = getChannelConnectionsErrorMessage(lastErr);
    setFetchError(detail);
    if (!silent) {
      toast.error(displayErrorMessage(detail ? `Bağlantı durumu alınamadı: ${detail}` : 'Bağlantı durumu alınamadı'));
    }
    setLoading(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- request config stable per mount
  }, []);
  useEffect(() => {
    fetchOverview({
      silent: true
    });
  }, [fetchOverview]);
  const getProvider = name => overview?.providers?.find(p => p.provider === name);

  // ── HotelRunner Connect ──
  const connectHR = async () => {
    if (!hrForm.token || !hrForm.hr_id) {
      toast.error('Token ve HR ID zorunludur');
      return;
    }
    setConnecting(true);
    try {
      const {
        data
      } = await axios.post(`/channel-manager/hotelrunner/connect`, {
        ...hrForm,
        environment: 'production'
      }, requestConfig);
      toast.success('HotelRunner bağlantısı başarıyla kuruldu!');
      setConnectDialog(null);
      setHrForm({
        token: '',
        hr_id: '',
        property_name: '',
        auto_sync_reservations: true,
        sync_interval_minutes: 15
      });
      fetchOverview();
    } catch (err) {
      toast.error(getChannelConnectionsErrorMessage(err, 'HotelRunner bağlantı hatası'));
    } finally {
      setConnecting(false);
    }
  };

  // ── Exely Connect ──
  const connectExely = async () => {
    if (!exelyForm.username || !exelyForm.password || !exelyForm.hotel_code) {
      toast.error('Kullanıcı adı, şifre ve otel kodu zorunludur');
      return;
    }
    setConnecting(true);
    try {
      const {
        data
      } = await axios.post(`/channel-manager/exely/connect`, exelyForm, requestConfig);
      toast.success('Exely bağlantısı başarıyla kuruldu!');
      setConnectDialog(null);
      setExelyForm({
        username: '',
        password: '',
        hotel_code: '',
        endpoint_url: '',
        property_name: '',
        currency: 'TRY',
        auto_sync_reservations: true,
        sync_interval_minutes: 15
      });
      fetchOverview();
    } catch (err) {
      toast.error(getChannelConnectionsErrorMessage(err, 'Exely bağlantı hatası'));
    } finally {
      setConnecting(false);
    }
  };

  // ── Test Connection ──
  const testConnection = async provider => {
    setTesting(provider);
    try {
      const endpoint = provider === 'hotelrunner' ? `/channel-manager/hotelrunner/test` : `/channel-manager/exely/test`;
      const {
        data
      } = await axios.post(endpoint, {}, requestConfig);
      if (data.success || data.connected) {
        toast.success(`${provider === 'hotelrunner' ? 'HotelRunner' : 'Exely'} bağlantısı aktif ve çalışıyor!`);
      } else {
        toast.error(`Bağlantı testi başarısız: ${data.error || 'Bilinmeyen hata'}`);
      }
    } catch (err) {
      toast.error(getChannelConnectionsErrorMessage(err, 'Bağlantı testi başarısız'));
    } finally {
      setTesting(null);
    }
  };

  // ── Disconnect ──
  const disconnect = async provider => {
    if (!(await confirmDialog({
      title: `${provider === 'hotelrunner' ? 'HotelRunner' : 'Exely'} bağlantısını kes?`,
      description: 'Rezervasyon ve ARI senkronizasyonu durur. Yeniden bağlanmak için geçerli kimlik bilgileri gerekir.',
      confirmText: 'Bağlantıyı Kes',
      variant: 'danger'
    }))) return;
    setDisconnecting(provider);
    try {
      const endpoint = provider === 'hotelrunner' ? `/channel-manager/hotelrunner/disconnect` : `/channel-manager/exely/disconnect`;
      await axios.delete(endpoint, requestConfig);
      toast.success(`${provider === 'hotelrunner' ? 'HotelRunner' : 'Exely'} bağlantısı kesildi`);
      fetchOverview();
    } catch (err) {
      toast.error(getChannelConnectionsErrorMessage(err, 'Bağlantı kesilirken hata oluştu'));
    } finally {
      setDisconnecting(null);
    }
  };
  const hr = getProvider('hotelrunner');
  const exely = getProvider('exely');
  const hotelRunnerStatus = getChannelOperationalStatus(hr);

  // ── Collect all connected OTA channels across all providers ──
  const allConnectedChannels = [];
  if (hr?.connected && hr?.channels?.length > 0) {
    hr.channels.forEach(ch => {
      const name = ch.name || ch.code || ch;
      if (name && !allConnectedChannels.includes(name)) allConnectedChannels.push(name);
    });
  }

  // ── HOTEL USER VIEW (non-superadmin) ──
  if (!isSuperAdmin) {
    return <Layout embedded={embedded} user={user} tenant={tenant} onLogout={onLogout}>
        <div className="p-4 md:p-6 space-y-6 max-w-4xl mx-auto" data-testid="channel-connections-page">

          {/* Header */}
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <h1 className="text-2xl font-bold text-slate-900" data-testid="page-title">Bağlı kanallar</h1>
              <p className="text-sm text-slate-500 mt-1">
                {t('cm.pages_ChannelConnections.otelinizin_bagli_oldugu_satis_kanallari_')}
              </p>
            </div>
            <Button variant="outline" size="sm" onClick={fetchOverview} disabled={loading} data-testid="refresh-btn">
              <RefreshCw className={`w-4 h-4 mr-2 ${loading ? 'animate-spin' : ''}`} />
              {t('cm.pages_ChannelConnections.yenile')}
            </Button>
          </div>

          {fetchError && !loading && <Card className="border-rose-200 bg-rose-50/50" data-testid="fetch-error-banner">
              <CardContent className="p-4 flex items-start gap-3">
                <AlertTriangle className="w-5 h-5 text-rose-600 mt-0.5 shrink-0" />
                <div className="flex-1 text-sm">
                  <p className="font-semibold text-rose-800">{t('cm.pages_ChannelConnections.baglanti_durumu_alinamadi')}</p>
                  <p className="text-rose-700 mt-0.5">{fetchError}</p>
                </div>
                <Button variant="outline" size="sm" onClick={() => fetchOverview()} disabled={loading}>
                  <RefreshCw className={`w-4 h-4 mr-1.5 ${loading ? 'animate-spin' : ''}`} />
                  Tekrar Dene
                </Button>
              </CardContent>
            </Card>}

          {!loading && hr?.connected && hr?.channels_stale && <Card className="border-amber-200 bg-amber-50/60" data-testid="active-channels-stale-banner">
              <CardContent className="p-4 flex items-start gap-3">
                <AlertTriangle className="w-5 h-5 text-amber-600 mt-0.5 shrink-0" />
                <div className="text-sm">
                  <p className="font-semibold text-amber-900">Aktif kanal listesi şu anda yenilenemedi</p>
                  <p className="text-amber-800 mt-0.5">
                    HotelRunner katalog listesi aktifmiş gibi gösterilmez. Varsa son doğrulanmış aktif kanal listesi gösteriliyor.
                  </p>
                </div>
              </CardContent>
            </Card>}

          {loading ? <div className="flex items-center justify-center py-16">
              <Loader2 className="w-8 h-8 animate-spin text-slate-400" />
            </div> : allConnectedChannels.length > 0 ? <>
              {/* Connection Status Summary */}
              <Card className={hotelRunnerStatus.key === 'production' ? 'border-green-200 bg-green-50/50' : 'border-amber-200 bg-amber-50/50'}>
                <CardContent className="p-4">
                  <div className="flex items-center gap-3">
                    <div className={`w-10 h-10 rounded-lg flex items-center justify-center ${hotelRunnerStatus.key === 'production' ? 'bg-green-100' : 'bg-amber-100'}`}>
                      {hotelRunnerStatus.key === 'production' ? <CheckCircle className="w-5 h-5 text-green-600" /> : <AlertTriangle className="w-5 h-5 text-amber-600" />}
                    </div>
                    <div>
                      <p className={`font-semibold ${hotelRunnerStatus.key === 'production' ? 'text-green-800' : 'text-amber-900'}`}>{hotelRunnerStatus.label}</p>
                      <p className={`text-sm ${hotelRunnerStatus.key === 'production' ? 'text-green-600' : 'text-amber-800'}`}>
                        {hotelRunnerStatus.key === 'production'
                          ? `${allConnectedChannels.length} ${t('cm.pages_ChannelConnections.satis_kanali_uzerinden_rezervasyon_alina')}`
                          : `${allConnectedChannels.length} doğrulanmış kanal listeleniyor; rezervasyon ve ARI akışı henüz üretim için hazır değil.`}
                      </p>
                    </div>
                  </div>
                </CardContent>
              </Card>

              {/* Connected Channels Grid */}
              <div>
                <h2 className="text-base font-semibold text-slate-700 mb-3" data-testid="connected-channels-title">
                  {t('cm.pages_ChannelConnections.bagli_satis_kanallari')}{allConnectedChannels.length})
                </h2>
                <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3">
                  {allConnectedChannels.map((channel, i) => <Card key={channel.id || i} className="border-slate-200 hover:border-green-300 transition-colors" data-testid={`channel-card-${i}`}>
                      <CardContent className="p-3 flex items-center gap-2.5">
                        <div className="w-8 h-8 rounded-full bg-green-100 flex items-center justify-center shrink-0">
                          <CheckCircle className="w-4 h-4 text-green-600" />
                        </div>
                        <span className="text-sm font-medium text-slate-800 truncate">{channel}</span>
                      </CardContent>
                    </Card>)}
                </div>
              </div>

              {/* Sync Status */}
              <Card>
                <CardContent className="p-4">
                  <div className="flex items-center gap-2 mb-3">
                    <ArrowDownUp className="w-4 h-4 text-slate-500" />
                    <span className="text-sm font-medium text-slate-700">Senkronizasyon Durumu</span>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
                    {hr?.connected && <div className="flex items-center justify-between p-2 rounded bg-slate-50">
                        <span className="text-slate-600">Otomatik Senk.</span>
                        {hr.auto_sync_reservations ? <span className="text-green-600 flex items-center gap-1 text-xs font-medium"><CheckCircle className="w-3 h-3" /> {t('cm.pages_ChannelConnections.aktif')}</span> : <span className="text-slate-400 text-xs">{t('cm.pages_ChannelConnections.pasif')}</span>}
                      </div>}
                    {hr?.last_sync_at && <div className="flex items-center justify-between p-2 rounded bg-slate-50">
                        <span className="text-slate-600">Son Senkronizasyon</span>
                        <span className="text-xs text-slate-500">{new Date(hr.last_sync_at).toLocaleDateString('tr-TR')}</span>
                      </div>}
                    {exely?.connected && <div className="flex items-center justify-between p-2 rounded bg-slate-50">
                        <span className="text-slate-600">Otomatik Senk.</span>
                        {exely.auto_sync_reservations ? <span className="text-green-600 flex items-center gap-1 text-xs font-medium"><CheckCircle className="w-3 h-3" /> {t('cm.pages_ChannelConnections.aktif_81c33')}</span> : <span className="text-slate-400 text-xs">{t('cm.pages_ChannelConnections.pasif_877f8')}</span>}
                      </div>}
                    {exely?.last_sync_at && <div className="flex items-center justify-between p-2 rounded bg-slate-50">
                        <span className="text-slate-600">Son Senkronizasyon</span>
                        <span className="text-xs text-slate-500">{new Date(exely.last_sync_at).toLocaleDateString('tr-TR')}</span>
                      </div>}
                  </div>
                </CardContent>
              </Card>
            </> : (/* No Channels Connected */
        <Card className="border-slate-200">
              <CardContent className="p-8 text-center">
                <WifiOff className="w-12 h-12 text-slate-300 mx-auto mb-3" />
                <h3 className="text-lg font-semibold text-slate-700 mb-1">{t('cm.pages_ChannelConnections.henuz_bagli_kanal_yok')}</h3>
                <p className="text-sm text-slate-500 max-w-md mx-auto">
                  {t('cm.pages_ChannelConnections.satis_kanallari_booking_com_expedia_vb_u')}
                </p>
              </CardContent>
            </Card>)}
        </div>
      </Layout>;
  }

  // ── SUPER ADMIN VIEW (full technical details) ──
  return <Layout embedded={embedded} user={user} tenant={tenant} onLogout={onLogout}>
      <div className="p-4 md:p-6 space-y-6 max-w-6xl mx-auto" data-testid="channel-connections-page">

        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h2 className="text-xl font-semibold text-slate-900" data-testid="page-title">{t('cm.pages_ChannelConnections.kanal_yonetimi')}</h2>
            <p className="text-sm text-slate-500 mt-1">
              {t('cm.pages_ChannelConnections.kanal_saglayicilarinizin_baglanti_durumu')}
            </p>
          </div>
          <Button variant="outline" size="sm" onClick={fetchOverview} disabled={loading} data-testid="refresh-btn">
            <RefreshCw className={`w-4 h-4 mr-2 ${loading ? 'animate-spin' : ''}`} />
            {t('cm.pages_ChannelConnections.yenile_aedf3')}
          </Button>
        </div>

        {/* Fetch Error Banner (mount/silent fail için toast yerine) */}
        {fetchError && !loading && <Card className="border-rose-200 bg-rose-50/50" data-testid="fetch-error-banner">
            <CardContent className="p-4 flex items-start gap-3">
              <AlertTriangle className="w-5 h-5 text-rose-600 mt-0.5 shrink-0" />
              <div className="flex-1 text-sm">
                <p className="font-semibold text-rose-800">{t('cm.pages_ChannelConnections.baglanti_durumu_alinamadi_d9121')}</p>
                <p className="text-rose-700 mt-0.5">{fetchError}</p>
              </div>
              <Button variant="outline" size="sm" onClick={() => fetchOverview()} disabled={loading}>
                <RefreshCw className={`w-4 h-4 mr-1.5 ${loading ? 'animate-spin' : ''}`} />
                Tekrar Dene
              </Button>
            </CardContent>
          </Card>}

        {/* Onboarding Guide (Sprint A info=sky paleti) */}
        <Card className="border-sky-200 bg-sky-50/50">
          <CardContent className="p-4">
            <div className="flex gap-3">
              <Info className="w-5 h-5 text-sky-600 mt-0.5 shrink-0" />
              <div className="text-sm text-sky-800 space-y-1">
                <p className="font-semibold">{t('cm.pages_ChannelConnections.yeni_otel_baglanti_rehberi')}</p>
                <ol className="list-decimal ml-4 space-y-0.5 text-sky-700">
                  <li>Kanal sağlayıcınızdan (HotelRunner / Exely) API kimlik bilgilerini alın</li>
                  <li>Aşağıdaki ilgili sağlayıcı kartından "Bağlan" düğmesine tıklayın</li>
                  <li>{t('cm.pages_ChannelConnections.kimlik_bilgilerini_girin_sistem_otomatik')}</li>
                  <li>{t('cm.pages_ChannelConnections.baglanti_kurulduktan_sonra_oda_eslemeler')}</li>
                  <li>Acenteler (Booking, Expedia vb.) HotelRunner/Exely panelinden bağlanır</li>
                </ol>
                <p className="text-xs text-sky-600 mt-2">
                  <strong>Not:</strong> {t('cm.pages_ChannelConnections.her_otel_icin_ayri_token_id_gereklidir_b')}
                </p>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* PMS Room Types Info */}
        {overview?.pms_room_types?.length > 0 && <Card>
            <CardContent className="p-4">
              <div className="flex items-center gap-2 mb-2">
                <Layers className="w-4 h-4 text-slate-500" />
                <span className="text-sm font-medium text-slate-700">{t('cm.pages_ChannelConnections.pms_oda_tipleri')}</span>
              </div>
              <div className="flex flex-wrap gap-2">
                {overview.pms_room_types.map(rt => <Badge key={rt} variant="secondary" className="text-xs">{/^[a-f0-9-]{24,}$/i.test(rt) ? t("experience.roomTypeMissing", "Oda tipi adı eksik") : rt}</Badge>)}
              </div>
            </CardContent>
          </Card>}

        {/* Provider Cards */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">

          {/* HotelRunner Card */}
          <ProviderCard provider="hotelrunner" displayName="HotelRunner" description="Booking.com, Expedia, EtsTur, JollyTur ve diger OTA baglantilari" data={hr} loading={loading} testing={testing === 'hotelrunner'} disconnecting={disconnecting === 'hotelrunner'} onConnect={() => setConnectDialog('hotelrunner')} onTest={() => testConnection('hotelrunner')} onDisconnect={() => disconnect('hotelrunner')} detailsPath="/hotelrunner" credentialFields={[{
          label: 'HR ID',
          value: hr?.hr_id
        }, {
          label: 'Ortam',
          value: hr?.environment === "live" || hr?.environment === "production" ? t("experience.live", "Canlı ortam") : ["test", "sandbox", "staging"].includes(hr?.environment) ? t("experience.test", "Test ortamı") : t("common.notSpecified", "Belirtilmedi")
        }]} extraInfo={hr?.channels?.length > 0 ? <div className="mt-3">
                <span className="text-xs font-medium text-slate-500">Bagli Acenteler:</span>
                <div className="flex flex-wrap gap-1 mt-1">
                  {hr.channels.map((ch, i) => <Badge key={ch.id || i} variant="outline" className="text-xs">
                      {ch.name || ch.code || ch}
                    </Badge>)}
                </div>
              </div> : null} />

          {/* Exely Card */}
          <ProviderCard provider="exely" displayName="Exely" description={t('cm.pages_ChannelConnections.soap_api_ile_acente_baglantilari_ve_musa')} data={exely} loading={loading} testing={testing === 'exely'} disconnecting={disconnecting === 'exely'} onConnect={() => setConnectDialog('exely')} onTest={() => testConnection('exely')} onDisconnect={() => disconnect('exely')} detailsPath="/exely" credentialFields={[{
          label: 'Otel Kodu',
          value: exely?.hotel_code
        }, {
          label: 'Para Birimi',
          value: exely?.currency
        }]} extraInfo={exely?.room_types?.length > 0 ? <div className="mt-3">
                <span className="text-xs font-medium text-slate-500">{t('cm.pages_ChannelConnections.oda_tipleri')}{exely.room_types.length}):</span>
                <div className="flex flex-wrap gap-1 mt-1">
                  {exely.room_types.slice(0, 5).map((rt, i) => <Badge key={rt.id || i} variant="outline" className="text-xs">
                      {rt.name || rt.code || rt}
                    </Badge>)}
                  {exely.room_types.length > 5 && <Badge variant="outline" className="text-xs">+{exely.room_types.length - 5}</Badge>}
                </div>
              </div> : null} />
        </div>

        {/* HotelRunner Connect Dialog */}
        <Dialog open={connectDialog === 'hotelrunner'} onOpenChange={o => !o && setConnectDialog(null)}>
          <DialogContent className="max-w-md" data-testid="hr-connect-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Network className="w-5 h-5 text-amber-600" />
                HotelRunner bağlantısı kur
              </DialogTitle>
              <DialogDescription>
                HotelRunner panelinizden aldiginiz API token ve HR ID bilgilerini girin.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-2">
              <div>
                <Label htmlFor="hr-token">API Token *</Label>
                <div className="relative">
                  <Input id="hr-token" type={showPassword.hrToken ? 'text' : 'password'} value={hrForm.token} onChange={e => setHrForm(f => ({
                  ...f,
                  token: e.target.value
                }))} placeholder="HotelRunner API token" data-testid="hr-token-input" />
                  <button type="button" className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600" onClick={() => setShowPassword(p => ({
                  ...p,
                  hrToken: !p.hrToken
                }))}>
                    {showPassword.hrToken ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
                <p className="text-xs text-slate-400 mt-1">HotelRunner &gt; Ayarlar &gt; API Entegrasyonu boluumunden alinir</p>
              </div>
              <div>
                <Label htmlFor="hr-id">HR ID (Otel ID) *</Label>
                <Input id="hr-id" value={hrForm.hr_id} onChange={e => setHrForm(f => ({
                ...f,
                hr_id: e.target.value
              }))} placeholder="ornek: 12345" data-testid="hr-id-input" />
                <p className="text-xs text-slate-400 mt-1">{t('cm.pages_ChannelConnections.hotelrunner_panelindeki_otel_kimlik_numa')}</p>
              </div>
              <div>
                <Label htmlFor="hr-name">{t('cm.pages_ChannelConnections.otel_adi')}</Label>
                <Input id="hr-name" value={hrForm.property_name} onChange={e => setHrForm(f => ({
                ...f,
                property_name: e.target.value
              }))} placeholder="Grand Hotel Istanbul" data-testid="hr-name-input" />
              </div>
              <div className="flex items-center justify-between">
                <Label htmlFor="hr-autosync" className="text-sm">{t('cm.pages_ChannelConnections.otomatik_rezervasyon_senkronizasyonu')}</Label>
                <Switch id="hr-autosync" checked={hrForm.auto_sync_reservations} onCheckedChange={v => setHrForm(f => ({
                ...f,
                auto_sync_reservations: v
              }))} />
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setConnectDialog(null)} disabled={connecting}>{t('cm.pages_ChannelConnections.iptal')}</Button>
              <Button onClick={connectHR} disabled={connecting} data-testid="hr-connect-submit">
                {connecting ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Link2 className="w-4 h-4 mr-2" />}
                Bağlan ve test et
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* Exely Connect Dialog */}
        <Dialog open={connectDialog === 'exely'} onOpenChange={o => !o && setConnectDialog(null)}>
          <DialogContent className="max-w-md" data-testid="exely-connect-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Network className="w-5 h-5 text-emerald-600" />
                Exely bağlantısı kur
              </DialogTitle>
              <DialogDescription>
                Exely'den aldiginiz SOAP API kimlik bilgilerini girin.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-2">
              <div>
                <Label htmlFor="exely-user">{t('cm.pages_ChannelConnections.kullanici_adi')}</Label>
                <Input id="exely-user" value={exelyForm.username} onChange={e => setExelyForm(f => ({
                ...f,
                username: e.target.value
              }))} placeholder="PMSConnect.XXXXXX" data-testid="exely-username-input" />
              </div>
              <div>
                <Label htmlFor="exely-pass">Şifre *</Label>
                <div className="relative">
                  <Input id="exely-pass" type={showPassword.exelyPass ? 'text' : 'password'} value={exelyForm.password} onChange={e => setExelyForm(f => ({
                  ...f,
                  password: e.target.value
                }))} placeholder="API şifresi" data-testid="exely-password-input" />
                  <button type="button" className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600" onClick={() => setShowPassword(p => ({
                  ...p,
                  exelyPass: !p.exelyPass
                }))}>
                    {showPassword.exelyPass ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
              </div>
              <div>
                <Label htmlFor="exely-hotel">Otel Kodu *</Label>
                <Input id="exely-hotel" value={exelyForm.hotel_code} onChange={e => setExelyForm(f => ({
                ...f,
                hotel_code: e.target.value
              }))} placeholder="501694" data-testid="exely-hotelcode-input" />
                <p className="text-xs text-slate-400 mt-1">{t('cm.pages_ChannelConnections.exely_tarafindan_verilen_otel_kodu')}</p>
              </div>
              <div>
                <Label htmlFor="exely-name">{t('cm.pages_ChannelConnections.otel_adi_b021a')}</Label>
                <Input id="exely-name" value={exelyForm.property_name} onChange={e => setExelyForm(f => ({
                ...f,
                property_name: e.target.value
              }))} placeholder="Grand Hotel Istanbul" data-testid="exely-name-input" />
              </div>
              <div>
                <Label htmlFor="exely-endpoint">Endpoint URL (Opsiyonel)</Label>
                <Input id="exely-endpoint" value={exelyForm.endpoint_url} onChange={e => setExelyForm(f => ({
                ...f,
                endpoint_url: e.target.value
              }))} placeholder="https://..." data-testid="exely-endpoint-input" />
              </div>
              <div className="flex items-center justify-between">
                <Label htmlFor="exely-autosync" className="text-sm">{t('cm.pages_ChannelConnections.otomatik_rezervasyon_senkronizasyonu_791b1')}</Label>
                <Switch id="exely-autosync" checked={exelyForm.auto_sync_reservations} onCheckedChange={v => setExelyForm(f => ({
                ...f,
                auto_sync_reservations: v
              }))} />
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setConnectDialog(null)} disabled={connecting}>{t('cm.pages_ChannelConnections.iptal_25174')}</Button>
              <Button onClick={connectExely} disabled={connecting} data-testid="exely-connect-submit">
                {connecting ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Link2 className="w-4 h-4 mr-2" />}
                Bağlan ve test et
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

      </div>
    </Layout>;
}

// ── Reusable Provider Card ──────────────────────────────────────────
function ProviderCard({
  provider,
  displayName,
  description,
  data,
  loading,
  testing,
  disconnecting,
  onConnect,
  onTest,
  onDisconnect,
  detailsPath,
  credentialFields,
  extraInfo
}) {
  const { t, i18n } = useTranslation();
  const connected = data?.connected;
  const mappings = data?.room_mappings_count || 0;
  const operationalStatus = getChannelOperationalStatus(data);
  const colorMap = {
    hotelrunner: {
      border: 'border-amber-200',
      bg: 'bg-amber-50',
      accent: 'text-amber-600',
      badge: 'bg-amber-100 text-amber-700'
    },
    exely: {
      border: 'border-emerald-200',
      bg: 'bg-emerald-50',
      accent: 'text-emerald-600',
      badge: 'bg-emerald-100 text-emerald-700'
    }
  };
  const colors = colorMap[provider] || colorMap.hotelrunner;
  return <Card className={`${connected ? colors.border : 'border-slate-200'} transition-all`} data-testid={`${provider}-card`}>
      <CardHeader className="pb-3">
        <div className="flex items-start justify-between">
          <div className="flex items-center gap-3">
            <div className={`w-10 h-10 rounded-lg flex items-center justify-center ${connected ? colors.bg : 'bg-slate-100'}`}>
              {connected ? <Wifi className={`w-5 h-5 ${colors.accent}`} /> : <WifiOff className="w-5 h-5 text-slate-400" />}
            </div>
            <div>
              <CardTitle className="text-lg">{displayName}</CardTitle>
              <CardDescription className="text-xs mt-0.5">{description}</CardDescription>
            </div>
          </div>
          {loading ? <Loader2 className="w-4 h-4 animate-spin text-slate-400" /> : <Badge className={`text-xs ${operationalStatus.intent === 'success' ? 'bg-green-100 text-green-700' : operationalStatus.intent === 'danger' ? 'bg-rose-100 text-rose-700' : operationalStatus.intent === 'warning' ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-500'}`} data-testid={`${provider}-status-badge`}>
              {operationalStatus.label}
            </Badge>}
        </div>
      </CardHeader>

      <CardContent className="space-y-3">
        {connected ? <>
            {/* Connection Details */}
            <div className="grid grid-cols-2 gap-2 text-sm">
              <div>
                <span className="text-slate-500 text-xs">Otel</span>
                <p className="font-medium text-slate-800 truncate">{data.property_name || '-'}</p>
              </div>
              {credentialFields?.map((field, i) => field.value ? <div key={i}>
                    <span className="text-slate-500 text-xs">{field.label}</span>
                    <p className="font-medium text-slate-800">{field.value}</p>
                  </div> : null)}
              <div>
                <span className="text-slate-500 text-xs">{t('cm.pages_ChannelConnections.oda_eslemesi')}</span>
                <p className="font-medium text-slate-800">
                  {mappings > 0 ? <span className="text-green-600">{mappings} eşleştirme</span> : <span className="text-amber-600">{t('cm.pages_ChannelConnections.henuz_yok')}</span>}
                </p>
              </div>
              <div>
                <span className="text-slate-500 text-xs">Oto. Senk.</span>
                <p className="font-medium text-slate-800">
                  {data.auto_sync_reservations ? <span className="text-green-600 flex items-center gap-1"><CheckCircle className="w-3 h-3" /> {t('cm.pages_ChannelConnections.aktif_81c33')}</span> : <span className="text-slate-400">{t('cm.pages_ChannelConnections.pasif_877f8')}</span>}
                </p>
              </div>
            </div>

            {/* Timestamps */}
            <div className="grid grid-cols-2 gap-2 text-xs text-slate-400 border-t pt-2">
              {data.connected_at && <div className="flex items-center gap-1">
                  <Clock className="w-3 h-3" />
                  {t('cm.pages_ChannelConnections.baglanti')} {new Date(data.connected_at).toLocaleDateString('tr-TR')}
                </div>}
              {(operationalStatus.last_successful_sync || data.last_successful_sync || data.last_sync_at) && <div className="flex items-center gap-1">
                  <ArrowDownUp className="w-3 h-3" />
                  Son başarılı: {new Date(operationalStatus.last_successful_sync || data.last_successful_sync || data.last_sync_at).toLocaleString('tr-TR')}
                </div>}
            </div>

            {operationalStatus.key !== 'production' && <div className={`flex items-start gap-2 rounded border p-2 text-xs ${operationalStatus.intent === 'danger' ? 'border-rose-200 bg-rose-50 text-rose-800' : 'border-amber-200 bg-amber-50 text-amber-800'}`} data-testid={`${provider}-operational-guidance`}>
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                <div>
                  <p className="font-medium">{operationalStatus.label}</p>
                  {operationalStatus.last_error && <p className="mt-0.5">{operationalStatus.last_error}</p>}
                  {operationalStatus.key === 'first_sync_pending' && <p className="mt-0.5">Bağlantı yapılandırıldı; ilk başarılı rezervasyon veya ARI senkronizasyonu tamamlanmadan bağlantı doğrulanmış kabul edilmez.</p>}
                  {operationalStatus.key === 'stale' && <p className="mt-0.5">Son başarılı senkronizasyon beklenen aralığı aştı. Bağlantıyı test edin ve kuyrukları kontrol edin.</p>}
                </div>
              </div>}

            {/* Extra Info (channels, room types) */}
            {extraInfo}

            {/* Mapping Warning */}
            {mappings === 0 && <div className="flex items-start gap-2 p-2 rounded bg-amber-50 border border-amber-200 text-xs text-amber-700">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <div>
                  <p className="font-medium">{t('cm.pages_ChannelConnections.oda_eslemesi_gerekli')}</p>
                  <p>{t('cm.pages_ChannelConnections.musaitlik_senkronizasyonu_icin_pms_oda_t')}</p>
                </div>
              </div>}

            {/* Actions */}
            <div className="flex flex-wrap gap-2 pt-1">
              <Button size="sm" variant="outline" onClick={onTest} disabled={testing} data-testid={`${provider}-test-btn`}>
                {testing ? <Loader2 className="w-3 h-3 mr-1.5 animate-spin" /> : <ShieldCheck className="w-3 h-3 mr-1.5" />}
                Test Et
              </Button>
              <Button size="sm" variant="outline" asChild>
                <a href={detailsPath} data-testid={`${provider}-details-link`}>
                  <Settings2 className="w-3 h-3 mr-1.5" />
                  {t('cm.pages_ChannelConnections.detayli_yonetim')}
                </a>
              </Button>
              <Button size="sm" variant="ghost" className="text-red-500 hover:text-red-700 hover:bg-red-50" onClick={onDisconnect} disabled={disconnecting} data-testid={`${provider}-disconnect-btn`}>
                {disconnecting ? <Loader2 className="w-3 h-3 mr-1.5 animate-spin" /> : <Unlink className="w-3 h-3 mr-1.5" />}
                {t('cm.pages_ChannelConnections.baglantiyi_kes')}
              </Button>
            </div>
          </> : <>
            <div className="text-center py-4">
              <WifiOff className="w-10 h-10 text-slate-300 mx-auto mb-2" />
              <p className="text-sm text-slate-500 mb-1">
                {displayName} bağlantısı kurulmamis
              </p>
              <p className="text-xs text-slate-400 mb-4">
                {t('cm.pages_ChannelConnections.baglanmak_icin')} {displayName} API kimlik bilgilerinizi girin
              </p>
              <Button onClick={onConnect} data-testid={`${provider}-connect-btn`}>
                <Link2 className="w-4 h-4 mr-2" />
                {displayName} bağlantısı kur
              </Button>
            </div>
          </>}
      </CardContent>
    </Card>;
}
