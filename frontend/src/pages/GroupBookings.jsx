import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { lazy, Suspense, useState, useEffect, useCallback } from 'react';
import axios from 'axios';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { PageHeader } from '@/components/ui/page-header';
import { KpiCard } from '@/components/ui/kpi-card';
import { StatusBadge } from '@/components/ui/status-badge';
import {
  Users, Plus, LogIn, LogOut, Search, Loader2, ChevronRight,
  Trash2, RefreshCw, BedDouble, Wallet, CreditCard,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { folioPayorLabel } from '@/lib/folioPresentation';

const ReservationDetailModal = lazy(() => import('@/pages/ReservationDetailModal'));

const todayISO = () => new Date().toISOString().slice(0, 10);
const tomorrowISO = () => {
  const d = new Date(); d.setDate(d.getDate() + 1);
  return d.toISOString().slice(0, 10);
};
const emptyRow = () => ({
  guest_name: '',
  room_id: '',
  check_in: todayISO(),
  check_out: tomorrowISO(),
  total_amount: '',
  adults: 1,
});

// B4: status i18n + intent eşlemesi (Sprint A StatusBadge ile uyumlu)
const STATUS_TR = {
  confirmed: 'Onaylı',
  pending: 'Beklemede',
  guaranteed: 'Garantili',
  checked_in: 'Giriş',
  checked_out: 'Çıkış',
  no_show: 'No-Show',
  cancelled: 'İptal',
};
const STATUS_INTENT = {
  confirmed: 'info',
  pending: 'neutral',
  guaranteed: 'warning',
  checked_in: 'success',
  checked_out: 'neutral',
  no_show: 'danger',
  cancelled: 'danger',
};
const labelStatus = (s) => STATUS_TR[(s || '').toLowerCase()] || s || '—';
const intentStatus = (s) => STATUS_INTENT[(s || '').toLowerCase()] || 'default';
const linkedBookingCount = (group) => group.bookings?.length ?? group.booking_ids?.length ?? 0;

function normalizeBulkError(error) {
  const value = String(error || '').toLocaleLowerCase('tr');
  if (value.includes('bağlı rezervasyon bulunamadı')) return 'Gruba bağlı rezervasyon bulunamadı';
  if (value.includes('salt okunurdur')) return 'Geçmiş rezervasyon işleme kapalı';
  if (value.includes('kbs kimlik')) return 'Giriş için KBS kimlik bilgileri eksik';
  if (value.includes('açık bakiye') || value.includes('kapatılmamış bakiye') || value.includes('balance') || value.includes('folio')) return 'Açık folyo bakiyesi bulunuyor';
  if (value.includes('business_date')) return 'PMS iş günü henüz planlanan çıkış tarihine ulaşmadı';
  if (value.includes('room')) return 'Oda durumu işlem için uygun değil';
  if (value.includes('status') || value.includes('checked_') || value.includes('no_show') || value.includes('cancel')) {
    return 'Rezervasyon durumu işlem için uygun değil';
  }
  return 'İşlem tamamlanamadı';
}

// Provider/internal kimlikleri göstermeden toplu işlem sonucunu özetle.
function showBulkErrors(title, errors) {
  if (!errors?.length) return;
  const reasonCounts = errors.reduce((counts, error) => {
    const reason = normalizeBulkError(error?.error);
    counts.set(reason, (counts.get(reason) || 0) + 1);
    return counts;
  }, new Map());
  const lines = Array.from(reasonCounts, ([reason, count]) => `• ${count} rezervasyon: ${reason}`);
  toast.error(title, {
    description: lines.join('\n'),
    duration: 8000,
  });
}

export default function GroupBookings({ user, tenant, onLogout }) {
  const { t } = useTranslation();
  const currency = cachedTenantCurrency();
  const [groups, setGroups] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [showCreate, setShowCreate] = useState(false);
  const [showDetail, setShowDetail] = useState(null);
  const [groupName, setGroupName] = useState('');
  const [searchBooking, setSearchBooking] = useState('');
  const [allBookings, setAllBookings] = useState([]);
  const [selectedBookingIds, setSelectedBookingIds] = useState([]);
  const [creating, setCreating] = useState(false);
  const [createMode, setCreateMode] = useState('existing'); // 'existing' | 'new'
  const [allRooms, setAllRooms] = useState([]);
  const [newRows, setNewRows] = useState([emptyRow()]);
  const [pendingBulkAction, setPendingBulkAction] = useState(null);
  const [bulkSubmitting, setBulkSubmitting] = useState(false);
  const [checkoutResult, setCheckoutResult] = useState(null);
  const [checkoutBookingId, setCheckoutBookingId] = useState(null);

  const loadGroups = useCallback(async () => {
    setRefreshing(true);
    try {
      const res = await axios.get(`/pms/group-bookings`, { params: { nocache: true } });
      setGroups(res.data.groups || []);
    } catch (e) {
      console.error(e);
      toast.error('Grup listesi yüklenemedi');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  const loadBookings = async () => {
    try {
      const res = await axios.get(`/pms/bookings`);
      setAllBookings(Array.isArray(res.data) ? res.data : (res.data.bookings || []));
    } catch (e) { console.error(e); }
  };

  const loadRooms = async () => {
    try {
      const res = await axios.get(`/pms/rooms`);
      setAllRooms(Array.isArray(res.data) ? res.data : (res.data.rooms || []));
    } catch (e) { console.error(e); }
  };

  const openCreateDialog = useCallback(() => {
    setShowCreate(true);
    setCreateMode('existing');
    setGroupName('');
    setSelectedBookingIds([]);
    setNewRows([emptyRow()]);
    Promise.all([loadBookings(), loadRooms()]);
  }, []);

  useEffect(() => { loadGroups(); }, [loadGroups]);

  const updateRow = (idx, patch) => {
    setNewRows((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  };
  const addRow = () => setNewRows((prev) => [...prev, emptyRow()]);
  const removeRow = (idx) => setNewRows((prev) => prev.filter((_, i) => i !== idx));

  const handleCreate = async () => {
    if (!groupName.trim()) {
      toast.error('Grup adı gerekli');
      return;
    }
    const payload = { group_name: groupName.trim() };
    if (createMode === 'existing') {
      if (selectedBookingIds.length === 0) {
        toast.error('En az 1 rezervasyon seçin');
        return;
      }
      payload.booking_ids = selectedBookingIds;
    } else {
      const cleanRows = newRows.filter((r) => r.guest_name.trim() || r.room_id);
      if (cleanRows.length === 0) {
        toast.error('En az 1 satır doldurun');
        return;
      }
      for (let i = 0; i < cleanRows.length; i++) {
        const r = cleanRows[i];
        if (!r.guest_name.trim()) { toast.error(`${i + 1}. satır: misafir adı zorunlu`); return; }
        if (!r.room_id) { toast.error(`${i + 1}. satır: oda seçin`); return; }
        if (!(parseFloat(r.total_amount) > 0)) { toast.error(`${i + 1}. satır: tutar girin`); return; }
        if (r.check_out <= r.check_in) { toast.error(`${i + 1}. satır: çıkış tarihi giriş sonrası olmalı`); return; }
      }
      payload.new_bookings = cleanRows.map((r) => ({
        guest_name: r.guest_name.trim(),
        room_id: r.room_id,
        check_in: r.check_in,
        check_out: r.check_out,
        total_amount: parseFloat(r.total_amount),
        adults: parseInt(r.adults, 10) || 1,
      }));
    }

    setCreating(true);
    try {
      const res = await axios.post(`/pms/group-bookings`, payload);
      const created = res.data?.created_booking_ids?.length || 0;
      toast.success(
        created > 0
          ? `Grup oluşturuldu (${created} yeni rezervasyon yaratıldı)`
          : 'Grup oluşturuldu'
      );
      setShowCreate(false);
      setGroupName('');
      setSelectedBookingIds([]);
      setNewRows([emptyRow()]);
      await loadGroups();
    } catch (e) {
      toast.error(displayErrorMessage('İşlem Hatası: ' + (e.response?.data?.detail || e.message)));
    } finally {
      setCreating(false);
    }
  };

  const handleGroupCheckin = async (groupId) => {
    try {
      const res = await axios.post(`/pms/group-bookings/${groupId}/check-in-all`);
      const ok = res.data.checked_in_count || 0;
      const alreadyCheckedIn = res.data.already_checked_in_count || 0;
      const errs = res.data.errors || [];
      if (ok > 0) toast.success(`${ok} rezervasyonun girişi tamamlandı`);
      if (alreadyCheckedIn > 0) toast.info(`${alreadyCheckedIn} rezervasyonun girişi daha önce tamamlanmış`);
      if (errs.length > 0) showBulkErrors(`${errs.length} rezervasyon giriş yapamadı`, errs);
      if (ok === 0 && alreadyCheckedIn === 0 && errs.length === 0) toast('Giriş yapılacak rezervasyon yok');
      loadGroups();
      if (showDetail) loadGroupDetail(groupId);
    } catch (e) {
      toast.error('Toplu giriş tamamlanamadı');
    }
  };

  const handleGroupCheckout = async (groupId) => {
    try {
      const res = await axios.post(`/pms/group-bookings/${groupId}/check-out-all`);
      const ok = res.data.checked_out_count || 0;
      const already = res.data.already_checked_out_count || 0;
      const errs = res.data.errors || [];
      if (ok > 0) toast.success(`${ok} rezervasyonun çıkışı tamamlandı`);
      if (already > 0) toast.info(`${already} rezervasyonun çıkışı daha önce tamamlanmış`);
      if (errs.length > 0) setCheckoutResult({ groupId, errors: errs });
      if (ok === 0 && already === 0 && errs.length === 0) toast('Çıkış yapılacak rezervasyon yok');
      loadGroups();
      if (showDetail) loadGroupDetail(groupId);
    } catch (e) {
      toast.error('Toplu çıkış tamamlanamadı');
    }
  };

  const requestBulkAction = (kind, group) => {
    const bookingCount = linkedBookingCount(group);
    if (!bookingCount) return;
    setPendingBulkAction({
      kind,
      groupId: group.id,
      groupName: group.group_name || 'Seçili grup',
      bookingCount,
    });
  };

  const confirmBulkAction = async () => {
    if (!pendingBulkAction || bulkSubmitting) return;
    const { kind, groupId } = pendingBulkAction;
    setBulkSubmitting(true);
    try {
      if (kind === 'checkin') await handleGroupCheckin(groupId);
      else await handleGroupCheckout(groupId);
      setPendingBulkAction(null);
    } finally {
      setBulkSubmitting(false);
    }
  };

  const loadGroupDetail = async (groupId) => {
    try {
      const res = await axios.get(`/pms/group-bookings/${groupId}`);
      setShowDetail(res.data);
    } catch (e) { toast.error('Detay yüklenemedi'); }
  };

  const toggleBookingSelection = (id) => {
    setSelectedBookingIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  // B2: cancelled + no_show + checked_out grup adayı olamaz
  const filteredBookings = allBookings.filter((b) => {
    if (b.group_booking_id) return false;
    const st = (b.status || '').toLowerCase();
    if (['cancelled', 'no_show', 'checked_out'].includes(st)) return false;
    if (!searchBooking) return true;
    const q = searchBooking.toLowerCase();
    return (b.guest_name || '').toLowerCase().includes(q)
      || String(b.room_number || '').includes(searchBooking);
  });

  // B3: tutarlılık — her zaman gerçek liste boyutunu kullan
  const detailRoomCount = showDetail ? linkedBookingCount(showDetail) : 0;

  return (
    <div className="p-4 md:p-6 space-y-5 max-w-6xl mx-auto">
      {/* B7: PageHeader + B8: Yenile butonu (Sprint A) */}
      <PageHeader
        icon={Users}
        title={t('cm.pages_GroupBookings.grup_rezervasyonlari')}
        subtitle={t('cm.pages_GroupBookings.grup_adi_altinda_bireysel_rezervasyonlar')}
        actions={
          <>
            <Button variant="outline" size="sm" onClick={loadGroups} disabled={refreshing}>
              <RefreshCw className={`w-4 h-4 mr-1.5 ${refreshing ? 'animate-spin' : ''}`} /> {t('cm.pages_GroupBookings.yenile')}
            </Button>
            {/* B6: primary CTA siyah (default) — amber/blue YOK */}
            <Button onClick={openCreateDialog} data-testid="create-group-btn">
              <Plus className="w-4 h-4 mr-2" /> {t('cm.pages_GroupBookings.yeni_grup')}
            </Button>
          </>
        }
      />

      {/* B9: cross-link metni — iki sayfanın AYRI sistemler olduğunu net söyler */}
      <p className="text-xs text-slate-500 -mt-2">
        Not: <strong>{t('cm.pages_GroupBookings.grup_blok_kontenjani')}</strong> {t('cm.pages_GroupBookings.ayri_bir_sayfada_yonetilir_bu_sayfa_bire')}
      </p>

      {loading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 className="w-8 h-8 animate-spin text-slate-400" />
        </div>
      ) : groups.length === 0 ? (
        // B10: boş durum CTA butonu
        <div className="text-center py-16 border border-dashed rounded-xl bg-white">
          <Users className="w-12 h-12 mx-auto mb-3 text-slate-300" />
          <p className="text-lg font-medium text-slate-700">{t('cm.pages_GroupBookings.henuz_grup_rezervasyon_yok')}</p>
          <p className="text-sm mt-1 text-slate-500">{t('cm.pages_GroupBookings.ilk_grubunuzu_olusturun')}</p>
          <Button onClick={openCreateDialog} className="mt-4">
            <Plus className="w-4 h-4 mr-2" /> {t('cm.pages_GroupBookings.yeni_grup_olustur')}
          </Button>
        </div>
      ) : (
        <div className="grid gap-4">
          {groups.map((g) => (
            <div
              key={g.id}
              className="border rounded-xl bg-white p-5 hover:shadow-md transition-shadow cursor-pointer"
              onClick={() => loadGroupDetail(g.id)}
              data-testid={`group-card-${g.id}`}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-4">
                  <div className="w-12 h-12 bg-slate-100 rounded-xl flex items-center justify-center">
                    <Users className="w-6 h-6 text-slate-700" />
                  </div>
                  <div>
                    <h3 className="font-bold text-slate-800">{g.group_name}</h3>
                    <div className="flex items-center gap-3 text-xs text-slate-500 mt-1">
                      <span>{linkedBookingCount(g) ? `${linkedBookingCount(g)} bağlı rezervasyon` : 'Bağlı rezervasyon yok'}</span>
                      <span>{formatCurrency(g.total_amount, g.currency || currency)}</span>
                      <span>{t('cm.pages_GroupBookings.odenen')} {formatCurrency(g.total_paid, g.currency || currency)}</span>
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <Button size="sm" variant="outline" onClick={(e) => { e.stopPropagation(); requestBulkAction('checkin', g); }}
                    className="h-8 text-xs" data-testid={`group-checkin-${g.id}`} disabled={bulkSubmitting || !linkedBookingCount(g)}>
                    <LogIn className="w-3 h-3 mr-1" /> {t('cm.pages_GroupBookings.toplu_giris')}
                  </Button>
                  <Button size="sm" variant="outline" onClick={(e) => { e.stopPropagation(); requestBulkAction('checkout', g); }}
                    className="h-8 text-xs" data-testid={`group-checkout-${g.id}`} disabled={bulkSubmitting || !linkedBookingCount(g)}>
                    <LogOut className="w-3 h-3 mr-1" /> {t('cm.pages_GroupBookings.toplu_cikis')}
                  </Button>
                  <ChevronRight className="w-4 h-4 text-slate-400" />
                </div>
              </div>
              {/* Mini booking list — StatusBadge ile uyumlu (B4) */}
              <div className="mt-3 flex flex-wrap gap-2">
                {(g.bookings || []).slice(0, 6).map((b) => (
                  <StatusBadge key={b.id} intent={intentStatus(b.status)}>
                    {b.room_number || '?'} · {b.guest_name?.split(' ')[0] || '—'}
                  </StatusBadge>
                ))}
                {(g.bookings?.length || 0) > 6 && (
                  <StatusBadge intent="neutral">+{g.bookings.length - 6}</StatusBadge>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Create Group Dialog */}
      <Dialog open={showCreate} onOpenChange={setShowCreate}>
        <DialogContent className="max-w-3xl max-h-[88vh] overflow-y-auto">
          <DialogHeader><DialogTitle>{t('cm.pages_GroupBookings.yeni_grup_olustur_654f9')}</DialogTitle></DialogHeader>
          <div className="space-y-4">
            <div>
              <Label>{t('cm.pages_GroupBookings.grup_adi')}</Label>
              <Input value={groupName} onChange={(e) => setGroupName(e.target.value)} placeholder={t('cm.pages_GroupBookings.ornek_abc_turizm_15_mart')} />
            </div>

            <div className="flex gap-1 bg-slate-100 p-1 rounded-lg">
              <button type="button" onClick={() => setCreateMode('existing')}
                className={`flex-1 text-sm font-medium py-2 rounded-md transition ${createMode === 'existing' ? 'bg-white shadow text-slate-900' : 'text-slate-500 hover:text-slate-700'}`}
                data-testid="tab-existing">
                {t('cm.pages_GroupBookings.mevcut_rezervasyonlari_grupla')}
              </button>
              <button type="button" onClick={() => setCreateMode('new')}
                className={`flex-1 text-sm font-medium py-2 rounded-md transition ${createMode === 'new' ? 'bg-white shadow text-slate-900' : 'text-slate-500 hover:text-slate-700'}`}
                data-testid="tab-new">
                {t('cm.pages_GroupBookings.yeni_rezervasyonlar_olustur')}
              </button>
            </div>

            {createMode === 'existing' ? (
              <>
                <div>
                  <Label>{t('cm.pages_GroupBookings.rezervasyonlari_sec')}{selectedBookingIds.length} {t('cm.pages_GroupBookings.secili')}</Label>
                  <div className="relative mt-1">
                    <Search className="absolute left-2 top-2 w-4 h-4 text-slate-400" />
                    <Input value={searchBooking} onChange={(e) => setSearchBooking(e.target.value)} placeholder={t('cm.pages_GroupBookings.misafir_adi_veya_oda_no')} className="pl-8" />
                  </div>
                </div>
                <div className="max-h-60 overflow-y-auto border rounded-lg">
                  {filteredBookings.length === 0 ? (
                    <div className="p-4 text-center text-slate-400 text-sm">{t('cm.pages_GroupBookings.uygun_rezervasyon_bulunamadi')}</div>
                  ) : (
                    filteredBookings.map((b) => (
                      <div key={b.id}
                        className={`flex items-center gap-3 p-3 border-b last:border-b-0 cursor-pointer hover:bg-slate-50 ${selectedBookingIds.includes(b.id) ? 'bg-sky-50' : ''}`}
                        onClick={() => toggleBookingSelection(b.id)}>
                        <input type="checkbox" checked={selectedBookingIds.includes(b.id)} onChange={() => {}} className="w-4 h-4" />
                        <div className="flex-1">
                          <div className="text-sm font-medium">{b.guest_name || '—'}</div>
                          <div className="text-xs text-slate-500">
                            {t('cm.pages_GroupBookings.oda')} {b.room_number || '?'} · {b.check_in?.toString().slice(0, 10)} → {b.check_out?.toString().slice(0, 10)}
                          </div>
                        </div>
                        <span className="text-sm font-medium text-slate-600">{formatCurrency(b.total_amount, b.currency || currency)}</span>
                      </div>
                    ))
                  )}
                </div>
              </>
            ) : (
              <>
                <div className="flex items-center justify-between">
                  <Label>Rezervasyonlar ({newRows.length} {t('cm.pages_GroupBookings.satir')}</Label>
                  <div className="flex items-center gap-2">
                    <Button type="button" size="sm" variant="outline"
                      onClick={() => {
                        const first = newRows[0];
                        if (!first) return;
                        setNewRows((prev) => prev.map((r) => ({ ...r, check_in: first.check_in, check_out: first.check_out })));
                        toast.success('Tarihler tüm satırlara uygulandı');
                      }}
                      className="h-8 text-xs">
                      {t('cm.pages_GroupBookings.tarihleri_esitle')}
                    </Button>
                    {/* B6: Satır Ekle artık default Button (siyah) */}
                    <Button type="button" size="sm" onClick={addRow} className="h-8 text-xs">
                      <Plus className="w-3 h-3 mr-1" /> {t('cm.pages_GroupBookings.satir_ekle')}
                    </Button>
                  </div>
                </div>
                <div className="border rounded-lg overflow-hidden">
                  <div className="max-h-[50vh] overflow-y-auto">
                    <table className="w-full text-sm">
                      <thead className="bg-slate-50 sticky top-0 z-10">
                        <tr>
                          <th className="text-left py-2 px-2 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.misafir')}</th>
                          <th className="text-left py-2 px-2 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.oda_4f450')}</th>
                          <th className="text-left py-2 px-2 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.giris')}</th>
                          <th className="text-left py-2 px-2 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.cikis')}</th>
                          <th className="text-right py-2 px-2 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.tutar_tl')}</th>
                          <th className="py-2 px-2"></th>
                        </tr>
                      </thead>
                      <tbody>
                        {newRows.map((r, idx) => (
                          <tr key={idx} className="border-t">
                            <td className="py-1 px-2">
                              <Input value={r.guest_name} onChange={(e) => updateRow(idx, { guest_name: e.target.value })}
                                placeholder="Ad Soyad" className="h-8 text-sm" />
                            </td>
                            <td className="py-1 px-2">
                              <select value={r.room_id} onChange={(e) => updateRow(idx, { room_id: e.target.value })}
                                className="h-8 text-sm border rounded px-2 w-full bg-white">
                                <option value="">{t('cm.pages_GroupBookings.sec')}</option>
                                {allRooms.map((room) => (
                                  <option key={room.id} value={room.id}>
                                    {room.room_number || room.number} {room.room_type ? `(${room.room_type})` : ''}
                                  </option>
                                ))}
                              </select>
                            </td>
                            <td className="py-1 px-2">
                              <Input type="date" value={r.check_in} onChange={(e) => updateRow(idx, { check_in: e.target.value })} className="h-8 text-sm" />
                            </td>
                            <td className="py-1 px-2">
                              <Input type="date" value={r.check_out} onChange={(e) => updateRow(idx, { check_out: e.target.value })} className="h-8 text-sm" />
                            </td>
                            <td className="py-1 px-2">
                              <Input type="number" min="0" step="0.01" value={r.total_amount}
                                onChange={(e) => updateRow(idx, { total_amount: e.target.value })}
                                placeholder="0" className="h-8 text-sm text-right" />
                            </td>
                            <td className="py-1 px-2 text-center">
                              <button type="button" onClick={() => removeRow(idx)}
                                disabled={newRows.length === 1}
                                className="text-rose-500 hover:text-rose-700 disabled:opacity-30">
                                <Trash2 className="w-4 h-4" />
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
                <p className="text-xs text-slate-500">
                  {t('cm.pages_GroupBookings.toplam_tutar')} <strong>{formatCurrency(newRows.reduce((s, r) => s + (parseFloat(r.total_amount) || 0), 0), currency)}</strong>
                  {' · '}{t('cm.pages_GroupBookings.misafir_adlari_placeholder_olarak_kayded')}
                </p>
              </>
            )}

            <div className="flex justify-end gap-2 pt-2 border-t">
              <Button variant="outline" onClick={() => setShowCreate(false)}>{t('cm.pages_GroupBookings.iptal')}</Button>
              <Button onClick={handleCreate} disabled={creating}>
                {creating && <Loader2 className="w-4 h-4 animate-spin mr-1" />} {t('cm.pages_GroupBookings.grup_olustur')}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Group Detail Dialog */}
      <Dialog open={!!showDetail} onOpenChange={() => setShowDetail(null)}>
        <DialogContent className="max-w-3xl max-h-[80vh] overflow-y-auto">
          <DialogHeader><DialogTitle>{showDetail?.group_name || 'Grup Detayı'}</DialogTitle></DialogHeader>
          {showDetail && (
            <div className="space-y-4">
              {/* B5: KpiCard Sprint A intent paleti (sky/emerald/amber) */}
              <div className="grid grid-cols-3 gap-3">
                <KpiCard icon={BedDouble} label={t('cm.pages_GroupBookings.toplam_oda')} value={detailRoomCount} intent="info" />
                <KpiCard icon={Wallet} label={t('cm.pages_GroupBookings.toplam_tutar_d7437')} value={formatCurrency(showDetail.total_amount, showDetail.currency || currency)} intent="success" />
                <KpiCard icon={CreditCard} label={t('cm.pages_GroupBookings.odenen_2beb0')} value={formatCurrency(showDetail.total_paid, showDetail.currency || currency)} intent="warning" />
              </div>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" onClick={() => requestBulkAction('checkin', showDetail)} className="h-8 text-xs" disabled={bulkSubmitting || !detailRoomCount}>
                  <LogIn className="w-3 h-3 mr-1" /> {t('cm.pages_GroupBookings.toplu_giris_dfd45')}
                </Button>
                <Button size="sm" variant="outline" onClick={() => requestBulkAction('checkout', showDetail)} className="h-8 text-xs" disabled={bulkSubmitting || !detailRoomCount}>
                  <LogOut className="w-3 h-3 mr-1" /> {t('cm.pages_GroupBookings.toplu_cikis_27723')}
                </Button>
              </div>
              <div className="border rounded-lg overflow-hidden">
                <table className="w-full text-sm">
                  <thead className="bg-slate-50">
                    <tr>
                      <th className="text-left py-2 px-3 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.misafir_633b8')}</th>
                      <th className="text-left py-2 px-3 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.oda_e4b47')}</th>
                      <th className="text-left py-2 px-3 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.tarih')}</th>
                      <th className="text-left py-2 px-3 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.durum')}</th>
                      <th className="text-right py-2 px-3 font-medium text-xs text-slate-500">{t('cm.pages_GroupBookings.tutar')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(showDetail.bookings || []).map((b) => (
                      <tr key={b.id} className="border-t">
                        <td className="py-2 px-3">
                          <div className="font-medium">{b.guest_name || b.guest_detail?.name || '—'}</div>
                        </td>
                        <td className="py-2 px-3">{b.room_number || '—'}</td>
                        <td className="py-2 px-3 text-xs">
                          {b.check_in?.toString().slice(0, 10)} → {b.check_out?.toString().slice(0, 10)}
                        </td>
                        <td className="py-2 px-3">
                          {/* B4: full status i18n */}
                          <StatusBadge intent={intentStatus(b.status)}>{labelStatus(b.status)}</StatusBadge>
                        </td>
                        <td className="py-2 px-3 text-right font-medium">{formatCurrency(b.total_amount, b.currency || showDetail.currency || currency)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={!!checkoutResult && !checkoutBookingId} onOpenChange={open => { if (!open) setCheckoutResult(null); }}>
        <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{t('groupCheckoutSettlement.title')}</DialogTitle>
            <DialogDescription>{t('groupCheckoutSettlement.description')}</DialogDescription>
          </DialogHeader>
          <ul className="space-y-3">
            {checkoutResult?.errors.map(issue => {
              const group = showDetail?.id === checkoutResult.groupId ? showDetail
                : groups.find(item => item.id === checkoutResult.groupId);
              const booking = group?.bookings?.find(row => row.id === issue.booking_id);
              return <li key={issue.booking_id} className="space-y-2 rounded-md border p-3 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="font-semibold">{booking?.guest_name || booking?.guest_detail?.name || t('groupCheckoutSettlement.reservation')}</p>
                    <p className="text-muted-foreground">{normalizeBulkError(issue.error)}</p>
                  </div>
                  {booking && <Button size="sm" variant="outline" onClick={() => { setCheckoutBookingId(issue.booking_id); setCheckoutResult(null); setShowDetail(null); }}>{t('groupCheckoutSettlement.openReservation')}</Button>}
                </div>
                {!!issue.folios?.length && <ul className="space-y-1">
                  {issue.folios.map(folio => <li key={`${folio.folio_id}:${folio.currency}`} className="flex flex-wrap justify-between gap-2">
                    <span>{folio.folio_number || '—'} · {folioPayorLabel(folio)}</span>
                    <strong>{t(folio.balance < 0 ? 'groupCheckoutSettlement.credit' : 'groupCheckoutSettlement.debit', { amount: formatCurrency(Math.abs(folio.balance), folio.currency) })}</strong>
                  </li>)}
                </ul>}
              </li>;
            })}
          </ul>
        </DialogContent>
      </Dialog>
      {checkoutBookingId && <Suspense fallback={null}>
        <ReservationDetailModal bookingId={checkoutBookingId} property={tenant} onClose={() => setCheckoutBookingId(null)} onOperationComplete={loadGroups} />
      </Suspense>}

      <AlertDialog
        open={!!pendingBulkAction}
        onOpenChange={(open) => {
          if (!open && !bulkSubmitting) setPendingBulkAction(null);
        }}
      >
        <AlertDialogContent className="z-[80]" data-testid="bulk-action-confirmation">
          <AlertDialogHeader>
            <AlertDialogTitle>
              {pendingBulkAction?.kind === 'checkin' ? 'Toplu Giriş Onayı' : 'Toplu Çıkış Onayı'}
            </AlertDialogTitle>
            <AlertDialogDescription>
              <strong>{pendingBulkAction?.groupName}</strong> grubundaki {pendingBulkAction?.bookingCount} rezervasyon kontrol edilecek.
              Uygun rezervasyonlar için {pendingBulkAction?.kind === 'checkin' ? 'giriş' : 'çıkış'} tamamlanacak.
              {pendingBulkAction?.kind === 'checkout' && <span className="mt-2 block">{t('groupCheckoutSettlement.confirmation')}</span>}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={bulkSubmitting}>Vazgeç</AlertDialogCancel>
            <AlertDialogAction onClick={confirmBulkAction} disabled={bulkSubmitting}>
              {bulkSubmitting && <Loader2 className="w-4 h-4 animate-spin mr-2" />}
              {pendingBulkAction?.kind === 'checkin' ? 'Toplu Girişi Onayla' : 'Toplu Çıkışı Onayla'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
