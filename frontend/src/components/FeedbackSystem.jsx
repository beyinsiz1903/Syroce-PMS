import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useEffect, useCallback, useMemo } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog';
import { ScrollArea } from '@/components/ui/scroll-area';
import {
  Star, MessageCircle, RefreshCw, Send, TrendingUp, Mail, Globe,
  Building2, ClipboardList, Inbox, Search, ExternalLink, CheckCircle2
} from 'lucide-react';
import { useTranslation } from 'react-i18next';

const SOURCE_META = {
  internal: { label: 'Otel İçi', color: 'bg-indigo-100 text-indigo-700 border-indigo-200', icon: Inbox },
  external: { label: 'Dış Platform', color: 'bg-blue-100 text-blue-700 border-blue-200', icon: Globe },
  survey: { label: 'Anket', color: 'bg-amber-100 text-amber-700 border-amber-200', icon: ClipboardList },
  department: { label: 'Departman', color: 'bg-emerald-100 text-emerald-700 border-emerald-200', icon: Building2 },
};

const PLATFORM_LABEL = {
  booking: 'Booking.com',
  google: 'Google',
  tripadvisor: 'TripAdvisor',
  expedia: 'Expedia',
  hotels: 'Hotels.com',
};

const renderStars = (rating, size = 'w-4 h-4') => (
  <div className="flex gap-0.5">
    {Array.from({ length: 5 }, (_, i) => (
      <Star key={i} className={`${size} ${i < (rating || 0) ? 'text-yellow-400 fill-yellow-400' : 'text-gray-300'}`} />
    ))}
  </div>
);

const formatDate = (raw) => {
  if (!raw) return '';
  try {
    return new Date(raw).toLocaleDateString('tr-TR', { day: '2-digit', month: 'short', year: 'numeric' });
  } catch {
    return String(raw).slice(0, 10);
  }
};

const FeedbackSystem = () => {
  const { t } = useTranslation();
  const [loading, setLoading] = useState(false);
  const [loadWarning, setLoadWarning] = useState('');
  const [view, setView] = useState('all');
  const [internal, setInternal] = useState([]);
  const [external, setExternal] = useState([]);
  const [surveys, setSurveys] = useState([]);
  const [department, setDepartment] = useState([]);

  const [respondDialog, setRespondDialog] = useState(null); // { id, source, guest_name }
  const [responseText, setResponseText] = useState('');
  const [sending, setSending] = useState(false);

  const [inviteOpen, setInviteOpen] = useState(false);
  const [bookings, setBookings] = useState([]);
  const [bookingsLoading, setBookingsLoading] = useState(false);
  const [bookingSearch, setBookingSearch] = useState('');
  const [sendingInvite, setSendingInvite] = useState(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setLoadWarning('');
    try {
      const results = await Promise.allSettled([
        axios.get('/crm/reviews'),
        axios.get('/feedback/external-reviews'),
        axios.get('/feedback/surveys'),
        axios.get('/feedback/department'),
      ]);
      const names = ['Otel İçi', 'Dış Platform', 'Anket', 'Departman'];
      const failed = results.flatMap((result, index) => result.status === 'rejected' ? [names[index]] : []);
      const [intRes, extRes, surveysRes, deptRes] = results.map(result => result.status === 'fulfilled' ? result.value : { data: null });

      setInternal(intRes.data?.reviews || []);
      setExternal(extRes.data?.reviews || []);
      setDepartment(deptRes.data?.feedback || []);

      const surveyList = surveysRes.data?.surveys || [];
      const responseAggregates = [];
      // Bound concurrency without silently dropping surveys after the first ten.
      for (let start = 0; start < surveyList.length; start += 10) {
        const batch = surveyList.slice(start, start + 10);
        const responses = await Promise.allSettled(batch.map(s => axios.get(`/feedback/surveys/${s.id}/responses`)));
        responses.forEach((result, index) => {
          const survey = batch[index];
          if (result.status === 'rejected') failed.push(`Anket: ${survey.survey_name || survey.id}`);
          else responseAggregates.push({ survey, responses: result.value.data?.responses || [] });
        });
      }
      setSurveys(responseAggregates);
      if (failed.length) setLoadWarning(`Yüklenemeyen kaynaklar: ${failed.join(', ')}. Sayılar yalnız yüklenen değerlendirmeleri kapsar.`);
    } catch {
      setLoadWarning('Geri bildirimler yüklenemedi. Görünen sayılar güncel kabul edilmemeli.');
      toast.error('Geri bildirimler yüklenemedi');
    }
    setLoading(false);
  }, []);

  useEffect(() => { loadAll(); }, [loadAll]);

  const respondToReview = async () => {
    if (!responseText.trim() || !respondDialog) return;
    setSending(true);
    try {
      const url = respondDialog.source === 'external'
        ? `/feedback/external-reviews/${respondDialog.id}/respond`
        : `/crm/reviews/${respondDialog.id}/respond`;
      await axios.post(url, { response: responseText });
      toast.success(respondDialog.source === 'external'
        ? 'Yanıt panelde kaydedildi. Dış platformda otomatik yayımlanmadı.'
        : 'Yanıt kaydedildi');
      setRespondDialog(null);
      setResponseText('');
      loadAll();
    } catch (err) {
      toast.error(displayErrorMessage(err?.response?.data?.detail || 'Yanıt gönderilemedi'));
    }
    setSending(false);
  };

  const openInvite = async () => {
    setInviteOpen(true);
    setBookingSearch('');
    setBookingsLoading(true);
    try {
      const res = await axios.get('/pms/bookings');
      const list = res.data?.bookings || res.data || [];
      setBookings(Array.isArray(list) ? list.filter(b => b.guest_email).slice(0, 200) : []);
    } catch {
      toast.error('Rezervasyonlar yüklenemedi');
      setBookings([]);
    }
    setBookingsLoading(false);
  };

  const sendInvite = async (booking) => {
    setSendingInvite(booking.id);
    try {
      const res = await axios.post('/feedback/review-invite', {
        booking_id: booking.id,
        guest_email: booking.guest_email,
      });
      if (res.data?.sent === false) {
        toast.warning('Davet kaydedildi ancak e-posta teslimi doğrulanmadı. E-posta sağlayıcısını kontrol edin.', { duration: 8000 });
      } else {
        toast.success(`Davet gönderildi: ${booking.guest_name || booking.guest_email}`);
      }
    } catch (err) {
      toast.error(displayErrorMessage(err?.response?.data?.detail || 'Davet gönderilemedi'));
    }
    setSendingInvite(null);
  };

  const combined = useMemo(() => {
    const items = [];
    internal.forEach(r => items.push({
      _key: `int-${r.id}`,
      _source: 'internal',
      id: r.id,
      guest_name: r.guest_name,
      rating: r.rating,
      comment: r.comment,
      response: r.response,
      created_at: r.created_at,
      category: r.category,
      sourceLabel: r.source === 'direct_invite' ? 'Davet ile' : null,
    }));
    external.forEach(r => items.push({
      _key: `ext-${r.id}`,
      _source: 'external',
      id: r.id,
      guest_name: r.reviewer_name,
      rating: r.rating,
      comment: r.review_text,
      response: r.response,
      created_at: r.review_date || r.received_at,
      sourceLabel: PLATFORM_LABEL[r.platform] || r.platform,
      sentiment: r.sentiment,
      external_url: r.review_url,
    }));
    surveys.forEach(({ survey, responses }) => {
      responses.forEach(resp => items.push({
        _key: `srv-${resp.id}`,
        _source: 'survey',
        id: resp.id,
        guest_name: resp.guest_name,
        rating: resp.overall_rating,
        comment: (resp.responses || []).filter(a => a.answer).map(a => a.answer).join(' • '),
        created_at: resp.submitted_at,
        sourceLabel: survey.survey_name,
      }));
    });
    department.forEach(f => items.push({
      _key: `dep-${f.id}`,
      _source: 'department',
      id: f.id,
      guest_name: f.guest_name,
      rating: f.rating,
      comment: f.comment,
      created_at: f.submitted_at,
      sourceLabel: f.department,
      staff: f.staff_member,
    }));
    return items.sort((a, b) => new Date(b.created_at || 0) - new Date(a.created_at || 0));
  }, [internal, external, surveys, department]);

  const stats = useMemo(() => {
    const breakdown = { internal: 0, external: 0, survey: 0, department: 0 };
    combined.forEach(c => { breakdown[c._source] = (breakdown[c._source] || 0) + 1; });
    const all = combined.filter(c => typeof c.rating === 'number' && c.rating > 0);
    if (all.length === 0) return { avg: 0, total: combined.length, sat: 0, breakdown };
    const avg = all.reduce((s, r) => s + r.rating, 0) / all.length;
    const sat = (all.filter(r => r.rating >= 4).length / all.length) * 100;
    return { avg: avg.toFixed(1), total: combined.length, sat: sat.toFixed(0), breakdown };
  }, [combined]);

  const visible = useMemo(() => {
    if (view === 'all') return combined;
    return combined.filter(c => c._source === view);
  }, [combined, view]);

  const filteredBookings = useMemo(() => {
    const s = bookingSearch.trim().toLowerCase();
    if (!s) return bookings;
    return bookings.filter(b =>
      (b.guest_name || '').toLowerCase().includes(s) ||
      (b.guest_email || '').toLowerCase().includes(s) ||
      (b.room_number || '').toString().includes(s)
    );
  }, [bookings, bookingSearch]);

  const getRatingBadge = (rating) => {
    if (!rating) return <Badge variant="outline" className="text-gray-500">{t('cm.components_FeedbackSystem.puanlanmamis')}</Badge>;
    if (rating >= 4) return <Badge className="bg-green-100 text-green-700">Memnun</Badge>;
    if (rating >= 3) return <Badge className="bg-yellow-100 text-yellow-700">Orta</Badge>;
    return <Badge className="bg-red-100 text-red-700">{t('cm.components_FeedbackSystem.memnun_degil')}</Badge>;
  };

  return (
    <div className="space-y-6">
      <div className="flex justify-between items-center flex-wrap gap-3">
        <div>
          <h3 className="text-2xl font-bold flex items-center gap-2">
            <MessageCircle className="w-6 h-6" /> {t('cm.components_FeedbackSystem.misafir_geri_bildirimleri')}
          </h3>
          <p className="text-gray-600 text-sm">{t('cm.components_FeedbackSystem.tum_kaynaklardan_gelen_degerlendirmeleri')}</p>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={loadAll} disabled={loading} data-testid="btn-feedback-refresh">
            <RefreshCw className={`w-4 h-4 mr-1 ${loading ? 'animate-spin' : ''}`} /> {t('cm.components_FeedbackSystem.yenile')}
          </Button>
          <Button size="sm" onClick={openInvite} data-testid="btn-feedback-invite">
            <Mail className="w-4 h-4 mr-2" /> {t('cm.components_FeedbackSystem.degerlendirme_iste')}
          </Button>
        </div>
      </div>

      {loadWarning && <div role="alert" className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">{loadWarning}</div>}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Card className="bg-yellow-50 border-yellow-200">
          <CardContent className="p-5 text-center">
            <Star className="w-6 h-6 mx-auto mb-1 text-yellow-500 fill-yellow-500" />
            <p className="text-xs text-yellow-600">Ortalama Puan</p>
            <p className="text-3xl font-bold text-yellow-700">{stats.avg}</p>
            <div className="flex justify-center mt-1">{renderStars(Math.round(stats.avg))}</div>
          </CardContent>
        </Card>
        <Card className="bg-blue-50 border-blue-200">
          <CardContent className="p-5 text-center">
            <MessageCircle className="w-6 h-6 mx-auto mb-1 text-blue-500" />
            <p className="text-xs text-blue-600">{t('cm.components_FeedbackSystem.toplam_degerlendirme')}</p>
            <p className="text-3xl font-bold text-blue-700">{stats.total}</p>
            <p className="text-xs text-blue-500 mt-1">
              {stats.breakdown.internal || 0} {t('cm.components_FeedbackSystem.otel_ici')} {stats.breakdown.external || 0} {t('cm.components_FeedbackSystem.dis')} {stats.breakdown.survey || 0} anket · {stats.breakdown.department || 0} dep.
            </p>
          </CardContent>
        </Card>
        <Card className="bg-green-50 border-green-200">
          <CardContent className="p-5 text-center">
            <TrendingUp className="w-6 h-6 mx-auto mb-1 text-green-500" />
            <p className="text-xs text-green-600">{t('cm.components_FeedbackSystem.memnuniyet_orani')}</p>
            <p className="text-3xl font-bold text-green-700">%{stats.sat}</p>
            <p className="text-xs text-green-500">{t('cm.components_FeedbackSystem.4_yildiz')}</p>
          </CardContent>
        </Card>
      </div>

      <Tabs value={view} onValueChange={setView}>
        <TabsList className="flex w-full max-w-3xl justify-start overflow-x-auto">
          <TabsTrigger className="shrink-0" value="all">{t('cm.components_FeedbackSystem.tumu')} ({combined.length})</TabsTrigger>
          <TabsTrigger className="shrink-0" value="internal">{t('cm.components_FeedbackSystem.otel_ici_6653c')} ({stats.breakdown.internal || 0})</TabsTrigger>
          <TabsTrigger className="shrink-0" value="external">{t('cm.components_FeedbackSystem.dis_platform')} ({stats.breakdown.external || 0})</TabsTrigger>
          <TabsTrigger className="shrink-0" value="survey">Anket ({stats.breakdown.survey || 0})</TabsTrigger>
          <TabsTrigger className="shrink-0" value="department">Departman ({stats.breakdown.department || 0})</TabsTrigger>
        </TabsList>

        <TabsContent value={view} className="mt-4">
          {visible.length === 0 ? (
            <Card>
              <CardContent className="py-12 text-center text-gray-500">
                <MessageCircle className="w-12 h-12 mx-auto mb-3 text-gray-300" />
                <p className="font-medium">{t('cm.components_FeedbackSystem.bu_kategoride_degerlendirme_yok')}</p>
                <p className="text-sm mt-1">{t('cm.components_FeedbackSystem.degerlendirme_iste_dugmesiyle_misafirler')}</p>
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-3">
              {visible.map((item) => {
                const meta = SOURCE_META[item._source] || SOURCE_META.internal;
                const SrcIcon = meta.icon;
                const canRespond = (item._source === 'internal' || item._source === 'external') && !item.response;
                return (
                  <Card key={item._key} className="hover:shadow-md transition">
                    <CardHeader className="pb-2">
                      <div className="flex justify-between items-start gap-2 flex-wrap">
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <CardTitle className="text-base">{item.guest_name || 'Misafir'}</CardTitle>
                            <Badge variant="outline" className={`${meta.color} text-xs`}>
                              <SrcIcon className="w-3 h-3 mr-1" /> {meta.label}
                            </Badge>
                            {item.sourceLabel && (
                              <Badge variant="outline" className="text-xs">{item.sourceLabel}</Badge>
                            )}
                          </div>
                          <div className="flex items-center gap-2 mt-1.5">
                            {renderStars(item.rating)}
                            {getRatingBadge(item.rating)}
                          </div>
                        </div>
                        <span className="text-xs text-gray-500 whitespace-nowrap">{formatDate(item.created_at)}</span>
                      </div>
                    </CardHeader>
                    <CardContent>
                      {item.comment && <p className="text-sm text-gray-700 mb-3 whitespace-pre-wrap">{item.comment}</p>}
                      {item.staff && (
                        <p className="text-xs text-gray-500 mb-2">Personel: {item.staff}</p>
                      )}
                      {item.response ? (
                        <div className="bg-blue-50 border border-blue-200 p-3 rounded-lg">
                          <p className="text-xs font-semibold text-blue-700 mb-1">{t('cm.components_FeedbackSystem.yonetim_yaniti')}</p>
                          <p className="text-sm text-gray-700">{item.response}</p>
                        </div>
                      ) : canRespond ? (
                        <div className="flex gap-2 flex-wrap">
                          <Button size="sm" variant="outline" onClick={() => { setRespondDialog({ id: item.id, source: item._source, guest_name: item.guest_name }); setResponseText(''); }}>
                            <Send className="w-4 h-4 mr-2" /> {t('cm.components_FeedbackSystem.yanitla')}
                          </Button>
                          {item.external_url && (
                            <Button size="sm" variant="ghost" asChild>
                              <a href={item.external_url} target="_blank" rel="noreferrer">
                                <ExternalLink className="w-4 h-4 mr-1" /> {t('cm.components_FeedbackSystem.platformda_goruntule')}
                              </a>
                            </Button>
                          )}
                        </div>
                      ) : null}
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          )}
        </TabsContent>
      </Tabs>

      {/* Respond Dialog */}
      <Dialog open={!!respondDialog} onOpenChange={(o) => { if (!o) { setRespondDialog(null); setResponseText(''); } }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t('cm.components_FeedbackSystem.degerlendirmeye_yanit_ver')}</DialogTitle>
            <DialogDescription>
              {respondDialog?.guest_name ? `${respondDialog.guest_name} adlı misafirin değerlendirmesine yanıt yazıyorsunuz.` : 'Yanıtınız panelde görünür olacak.'}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <Textarea
              value={responseText}
              onChange={(e) => setResponseText(e.target.value)}
              rows={5}
              placeholder={t('cm.components_FeedbackSystem.misafire_tesekkur_edin_geri_bildirimini_')}
              maxLength={2000}
            />
            <p className="text-xs text-gray-500">{responseText.length} / 2000 karakter</p>
            {respondDialog?.source === 'external' && <p className="text-sm text-amber-800">Yanıt bu panelde kaydedilir; dış platformda otomatik yayımlanmaz.</p>}
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => { setRespondDialog(null); setResponseText(''); }}>{t('cm.components_FeedbackSystem.iptal')}</Button>
              <Button onClick={respondToReview} disabled={!responseText.trim() || sending}>
                <Send className="w-4 h-4 mr-2" /> {sending ? 'Gönderiliyor...' : 'Gönder'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Invite Dialog */}
      <Dialog open={inviteOpen} onOpenChange={setInviteOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>{t('cm.components_FeedbackSystem.misafire_degerlendirme_daveti_gonder')}</DialogTitle>
            <DialogDescription>
              {t('cm.components_FeedbackSystem.e_posta_adresi_kayitli_olan_misafirlerin')}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
              <Input
                className="pl-9"
                placeholder={t('cm.components_FeedbackSystem.misafir_adi_e_posta_veya_oda_numarasi_ar')}
                value={bookingSearch}
                onChange={(e) => setBookingSearch(e.target.value)}
              />
            </div>
            <ScrollArea className="h-[420px] pr-3">
              {bookingsLoading ? (
                <div className="py-8 text-center text-gray-500">{t('cm.components_FeedbackSystem.rezervasyonlar_yukleniyor')}</div>
              ) : filteredBookings.length === 0 ? (
                <div className="py-8 text-center text-gray-500">
                  <Mail className="w-10 h-10 mx-auto mb-2 text-gray-300" />
                  <p className="text-sm">{t('cm.components_FeedbackSystem.e_postasi_kayitli_misafir_bulunamadi')}</p>
                </div>
              ) : (
                <div className="space-y-2">
                  {filteredBookings.map((b) => (
                    <Card key={b.id} className="border">
                      <CardContent className="p-3 flex items-center justify-between gap-3">
                        <div className="min-w-0">
                          <p className="font-medium text-sm truncate">{b.guest_name || 'Misafir'}</p>
                          <p className="text-xs text-gray-500 truncate">{b.guest_email}</p>
                          <p className="text-xs text-gray-400 mt-0.5">
                            {t('cm.components_FeedbackSystem.oda')} {b.room_number || '-'} · {formatDate(b.check_in)} → {formatDate(b.check_out)}
                          </p>
                        </div>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => sendInvite(b)}
                          disabled={sendingInvite === b.id}
                        >
                          {sendingInvite === b.id ? (
                            <><RefreshCw className="w-4 h-4 mr-1 animate-spin" /> {t('cm.components_FeedbackSystem.gonderiliyor')}</>
                          ) : (
                            <><Send className="w-4 h-4 mr-1" /> {t('cm.components_FeedbackSystem.gonder')}</>
                          )}
                        </Button>
                      </CardContent>
                    </Card>
                  ))}
                </div>
              )}
            </ScrollArea>
            <div className="flex items-center gap-2 text-xs text-gray-500 pt-1 border-t">
              <CheckCircle2 className="w-3.5 h-3.5 text-green-500" />
              <span>{t('cm.components_FeedbackSystem.baglanti_30_gun_gecerlidir_ve_tek_kullan')}</span>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default FeedbackSystem;
