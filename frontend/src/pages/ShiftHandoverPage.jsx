import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useEffect, useState, useCallback, useRef } from 'react';
import api from '@/api/axios';
import { Card } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Loader2, ClipboardCheck, AlertTriangle, Check, Trash2, Plus, Inbox } from 'lucide-react';
import { toast } from 'sonner';

import ReservationPicker from '@/components/experience/ReservationPicker';
import { confirmDialog, promptDialog } from '@/lib/dialogs';
import { useTranslation } from 'react-i18next';
import { localIsoDate, useBusinessDate } from '@/hooks/useBusinessDate';

const SHIFTS = [
  { v: 'morning',   l: 'Sabah (07:00–15:00)' },
  { v: 'afternoon', l: 'Öğleden Sonra (15:00–23:00)' },
  { v: 'night',     l: 'Gece (23:00–07:00)' },
];
const PRIORITIES = [
  { v: 'low',    l: 'Düşük',  cls: 'bg-slate-100 text-slate-700 border-slate-200' },
  { v: 'normal', l: 'Normal', cls: 'bg-sky-100 text-sky-800 border-sky-200' },
  { v: 'high',   l: 'Acil',   cls: 'bg-rose-100 text-rose-800 border-rose-200' },
];

export const isSameShiftTransfer = (shift, toShift) => Boolean(shift && toShift && shift === toShift);

export default function ShiftHandoverPage({ user, tenant, onLogout }) {
  const { t, i18n } = useTranslation();
  const localToday = useRef(localIsoDate()).current;
  const operationalBusinessDate = useBusinessDate();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [statusFilter, setStatusFilter] = useState('open');
  const [businessDate, setBusinessDate] = useState(localToday);
  const [form, setForm] = useState({
    business_date: localToday,
    shift: 'afternoon',
    to_shift: 'night',
    priority: 'normal',
    note: '',
    related_room: '',
    related_booking_id: '',
  });
  const [creating, setCreating] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [loadError, setLoadError] = useState(false);

  // Vardiya notları, tarayıcının UTC gününe değil Night Audit'in yönettiği
  // PMS iş gününe yazılmalıdır. Kullanıcı tarihi elle değiştirdiyse seçim
  // korunur.
  useEffect(() => {
    if (!operationalBusinessDate || operationalBusinessDate === localToday) return;
    setBusinessDate((current) => current === localToday ? operationalBusinessDate : current);
    setForm((current) => current.business_date === localToday
      ? { ...current, business_date: operationalBusinessDate }
      : current);
  }, [localToday, operationalBusinessDate]);

  const load = useCallback(async () => {
    setLoading(true); setLoadError(false);
    try {
      const params = { status: statusFilter, limit: 200 };
      if (businessDate) params.business_date = businessDate;
      const { data } = await api.get('/pms/shift-handover', { params });
      setItems(data.items || []); setHasMore(Boolean(data.has_more));
    } catch (e) {
      setLoadError(true);
      toast.error(displayErrorMessage('Yükleme hatası: ' + (e.response?.data?.detail || e.message)));
    } finally { setLoading(false); }
  }, [statusFilter, businessDate]);

  useEffect(() => { load(); }, [load]);

  const create = async () => {
    if (!form.note.trim()) { toast.error('Not boş olamaz'); return; }
    if (isSameShiftTransfer(form.shift, form.to_shift)) {
      toast.error('Devreden ve devralan vardiya aynı olamaz');
      return;
    }
    setCreating(true);
    try {
      const payload = { ...form };
      Object.keys(payload).forEach(k => { if (payload[k] === '') delete payload[k]; });
      await api.post('/pms/shift-handover', payload);
      toast.success('Devir notu eklendi'); setFormOpen(false);
      setForm(p => ({ ...p, note: '', related_room: '', related_booking_id: '' }));
      load();
    } catch (e) { toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message))); }
    finally { setCreating(false); }
  };

  const ack = async (id) => {
    try {
      await api.patch(`/pms/shift-handover/${id}/acknowledge`, {});
      toast.success('Devir notu devralındı');
      load();
    } catch (e) { toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message))); }
  };

  const advance = async (item, status) => {
    const note = status === 'resolved' ? await promptDialog({ message: t('experience.resolutionPrompt', 'Yapılan işlemi ve sonucu yazın:') }) : null;
    if (status === 'resolved' && !note) return;
    try {
      await api.patch(`/pms/shift-handover/${item.id}/progress`, { status, resolution_note: note });
      toast.success(t('experience.handoverUpdated', 'Devir durumu güncellendi'));
      load();
    } catch (error) { toast.error(displayErrorMessage(error.response?.data?.detail || t('experience.updateError', 'İşlem kaydedilemedi. Listeyi yenileyin.'))); }
  };

  const remove = async (id) => {
    if (!await confirmDialog({ message: 'Bu devir notunu silmek istediğinize emin misiniz?', variant: 'danger' })) return;
    try {
      await api.delete(`/pms/shift-handover/${id}`);
      toast.success('Silindi');
      load();
    } catch (e) { toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message))); }
  };

  const prioMeta = (p) => PRIORITIES.find(x => x.v === p) || PRIORITIES[1];
  const shiftLabel = (s) => SHIFTS.find(x => x.v === s)?.l || s;

  return (
    <>
      <div className="p-4 md:p-6 max-w-7xl mx-auto space-y-4" data-testid="shift-handover-page">
        {/* Header */}
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2 text-slate-900">
            <ClipboardCheck className="w-6 h-6 text-amber-600" /> {t('cm.pages_ShiftHandoverPage.vardiya_devir_notlari')}
          </h1>
          <p className="text-sm text-slate-500 mt-1">{t('cm.pages_ShiftHandoverPage.follow_up_description', 'Sonraki vardiyanın takip edeceği işleri kaydedin. Tahsilat, iade ve kasa sayımı için Kasa ekranını kullanın.')}</p>
        </div>

        <Button variant="outline" aria-expanded={formOpen} onClick={() => setFormOpen(!formOpen)}><Plus className="mr-2 h-4 w-4" />{t("cm.pages_ShiftHandoverPage.yeni_devir_notu")}</Button>
        {/* Yeni devir notu formu */}
        {formOpen && <Card className="p-4 border-amber-200 bg-amber-50/30">
          <h2 className="text-sm font-semibold mb-3 flex items-center gap-2 text-slate-900">
            <Plus className="w-4 h-4 text-amber-600" /> {t('cm.pages_ShiftHandoverPage.yeni_devir_notu')}
          </h2>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <div>
              <Label className="text-xs">{t('cm.pages_ShiftHandoverPage.is_gunu')}</Label>
              <Input type="date" value={form.business_date} onChange={e => setForm(p => ({ ...p, business_date: e.target.value }))} className="h-9" />
            </div>
            <div>
              <Label className="text-xs">Devreden Vardiya</Label>
              <Select value={form.shift} onValueChange={v => setForm(p => ({ ...p, shift: v }))}>
                <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                <SelectContent>{SHIFTS.map(s => <SelectItem key={s.v} value={s.v}>{s.l}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div>
              <Label className="text-xs">Devralan Vardiya</Label>
              <Select value={form.to_shift} onValueChange={v => setForm(p => ({ ...p, to_shift: v }))}>
                <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                <SelectContent>{SHIFTS.map(s => <SelectItem key={s.v} value={s.v}>{s.l}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div>
              <Label className="text-xs">{t('cm.pages_ShiftHandoverPage.oncelik')}</Label>
              <Select value={form.priority} onValueChange={v => setForm(p => ({ ...p, priority: v }))}>
                <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                <SelectContent>{PRIORITIES.map(p => <SelectItem key={p.v} value={p.v}>{p.l}</SelectItem>)}</SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-3">
            <div>
              <Label className="text-xs text-slate-600">{t('cm.pages_ShiftHandoverPage.ilgili_oda')} <span className="opacity-60">(opsiyonel)</span></Label>
              <Input value={form.related_room} onChange={e => setForm(p => ({ ...p, related_room: e.target.value }))} placeholder={t('cm.pages_ShiftHandoverPage.orn_204')} className="h-9" />
            </div>
            <div>
              <Label className="text-xs text-slate-600">{t('cm.pages_ShiftHandoverPage.ilgili_rezervasyon_id')} <span className="opacity-60">(opsiyonel)</span></Label>
              <ReservationPicker value={form.related_booking_id} onSelect={booking => setForm(p => ({ ...p, related_booking_id: booking?.id || "", related_room: booking?.room_number || p.related_room }))} />
            </div>
          </div>
          <div className="mt-3">
            <Label className="text-xs">Not <span className="text-rose-500">*</span></Label>
            <Textarea
              value={form.note}
              onChange={e => setForm(p => ({ ...p, note: e.target.value }))}
              rows={4}
              className="min-h-[110px] resize-y"
              placeholder={t('cm.pages_ShiftHandoverPage.orn_312_nolu_odada_klima_arizasi_teknik_')}
            />
          </div>
          <div className="mt-3 flex justify-end">
            <Button onClick={create} disabled={creating} className="bg-amber-600 hover:bg-amber-700 text-white">
              {creating ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Plus className="w-4 h-4 mr-2" />}
              {t('cm.pages_ShiftHandoverPage.devir_notu_ekle')}
            </Button>
          </div>
        </Card>}

        {/* Liste filtreleri + içerik */}
        <Card className="p-4 border-slate-200">
          <div className="flex items-center justify-between mb-3 gap-3 flex-wrap">
            <Tabs value={statusFilter} onValueChange={setStatusFilter}>
              <TabsList className="h-auto flex-wrap">
                <TabsTrigger value="open">{t('cm.pages_ShiftHandoverPage.acik')}</TabsTrigger>
                <TabsTrigger value="acknowledged">{t("experience.workStatus.acknowledged", "Devralındı")}</TabsTrigger><TabsTrigger value="in_progress">{t("experience.workStatus.in_progress", "İşlemde")}</TabsTrigger><TabsTrigger value="resolved">{t("experience.workStatus.resolved", "Tamamlandı")}</TabsTrigger>
                <TabsTrigger value="all">{t('cm.pages_ShiftHandoverPage.tumu')}</TabsTrigger>
              </TabsList>
            </Tabs>
            <div className="flex items-center gap-2">
              <Label className="text-xs whitespace-nowrap text-slate-600">{t('cm.pages_ShiftHandoverPage.tarih')}</Label>
              <Input type="date" value={businessDate} onChange={e => setBusinessDate(e.target.value)} className="h-8 w-40" />
              <Button size="sm" variant="outline" onClick={() => setBusinessDate('')} className="border-slate-300 text-slate-600">
                Filtreyi Temizle
              </Button>
            </div>
          </div>

          {loading && (
            <div className="text-center py-8 text-slate-500">
              <Loader2 className="inline w-5 h-5 animate-spin" /> {t('cm.pages_ShiftHandoverPage.yukleniyor')}
            </div>
          )}

          {loadError && <div role="alert" className="mb-3 rounded border border-amber-300 p-3">{t("experience.loadError", "Liste yüklenemedi. Yeniden deneyin.")}<Button variant="outline" onClick={load}>{t("common.refresh", "Yenile")}</Button></div>}
          {hasMore && <p className="mb-3 text-sm text-muted-foreground">{t("experience.previewLimit", "Bu liste bir önizlemedir. Tüm kayıtlar için kaynak ekranını açın.")}</p>}
          {!loading && !loadError && items.length === 0 && (
            <div className="text-center py-12 px-4 border-2 border-dashed border-slate-200 rounded-lg">
              <Inbox className="w-10 h-10 text-slate-300 mx-auto mb-2" />
              <div className="text-sm font-medium text-slate-700">{t('cm.pages_ShiftHandoverPage.no_matching_notes', 'Seçili filtrelere uyan devir notu yok.')}</div>
              <div className="text-xs text-slate-500 mt-1">{t('cm.pages_ShiftHandoverPage.notes_filter_hint', 'Tüm durumları görüntüleyin, tarihi değiştirin veya yeni bir not ekleyin.')}</div>
            </div>
          )}

          <div className="space-y-2">
            {items.map(it => {
              const pm = prioMeta(it.priority);
              return (
                <div key={it.id} className={`border rounded-lg p-3 ${it.acknowledged ? 'bg-slate-50 opacity-75 border-slate-200' : it.priority === 'high' ? 'bg-white border-rose-200' : 'bg-white border-slate-200'}`}>
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2 flex-wrap mb-1.5">
                        <Badge className={pm.cls}>
                          {it.priority === 'high' && <AlertTriangle className="w-3 h-3 mr-1" />}
                          {pm.l}
                        </Badge>
                        <Badge variant="outline" className="text-xs border-slate-200">{it.business_date}</Badge>
                        <Badge variant="outline" className="text-xs border-slate-200">
                          {shiftLabel(it.shift)}{it.to_shift ? ` → ${shiftLabel(it.to_shift)}` : ''}
                        </Badge>
                        {it.related_room && <Badge variant="outline" className="text-xs border-slate-200">{t('cm.pages_ShiftHandoverPage.oda')} {it.related_room}</Badge>}
                        {it.acknowledged && (
                          <Badge className="bg-emerald-100 text-emerald-700 border-emerald-200">
                            <Check className="w-3 h-3 mr-1" />{t(`experience.workStatus.${it.status || "acknowledged"}`, "Devralındı")}
                          </Badge>
                        )}
                      </div>
                      <div className="text-sm text-slate-800 whitespace-pre-wrap">{it.note}</div>
                      {it.resolution_note && <p className="mt-2 rounded bg-emerald-50 p-2 text-sm text-emerald-950">{it.resolution_note} · {it.resolved_by_name}</p>}
                      <div className="text-[11px] text-slate-500 mt-2">
                        {it.from_user_name} · {new Date(it.created_at).toLocaleString(i18n.language)}
                        {it.acknowledged && it.acknowledged_by_name && (
                          <> · Devralan: {it.acknowledged_by_name} ({new Date(it.acknowledged_at).toLocaleString(i18n.language)})</>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-col gap-1.5 shrink-0">
                      {!it.acknowledged && (
                        <Button size="sm" onClick={() => ack(it.id)} className="bg-emerald-600 hover:bg-emerald-700 h-8">
                          <Check className="w-3.5 h-3.5 mr-1" /> {t("experience.acknowledge", "Devral")}
                        </Button>
                      )}
                      {it.acknowledged && it.status !== "resolved" && <><Button size="sm" variant="outline" onClick={() => advance(it, "resolved")}>{t("experience.resolve", "Sonuçlandır")}</Button>{it.status !== "in_progress" && <Button size="sm" variant="outline" onClick={() => advance(it, "in_progress")}>{t("experience.startWork", "İşleme al")}</Button>}</>}
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => remove(it.id)}
                        className="h-8 text-rose-600 hover:text-rose-700 hover:bg-rose-50"
                        aria-label="Devir notunu sil"
                        title="Devir notunu sil"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </Button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      </div>
    </>
  );
}
