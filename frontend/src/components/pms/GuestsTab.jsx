import { interfaceLabel } from '@/utils/interfaceLabel';
import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useState, useMemo, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { toast } from 'sonner';
import { confirmDialog } from '@/lib/dialogs';
import { TabsContent } from '@/components/ui/tabs';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { Plus, User, Search, Star, Phone, Mail, CreditCard, MapPin, Merge, Settings, UserCheck, History } from 'lucide-react';

const GuestsTab = ({ guests, setOpenDialog, setSelectedGuest360, loadGuest360, setNewBooking, onGuestsChanged }) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const tc = (k) => t(`pmsComponents.guests.${k}`);

  const [searchQuery, setSearchQuery] = useState('');
  const [searchField, setSearchField] = useState('all');
  const [showMergeDialog, setShowMergeDialog] = useState(false);
  const [mergeGuest1, setMergeGuest1] = useState('');
  const [mergeGuest2, setMergeGuest2] = useState('');
  const [mergeSaving, setMergeSaving] = useState(false);
  const [showPreferencesDialog, setShowPreferencesDialog] = useState(false);
  const [selectedGuestForPref, setSelectedGuestForPref] = useState(null);
  const [preferencesSaving, setPreferencesSaving] = useState(false);
  const [preferences, setPreferences] = useState({
    pillow_type: '', room_temperature: '', floor_preference: '',
    newspaper: '', minibar_preference: '', smoking: false,
    extra_towels: false, late_checkout_preferred: false, notes: ''
  });

  const [directoryResult, setDirectoryResult] = useState(null);
  const [directoryRevision, setDirectoryRevision] = useState(0);
  const query = searchQuery.trim();
  useEffect(() => {
    if (query.length < 2) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const { data } = await axios.get('/pms/guests/profile-search', { params: { q: query }, signal: controller.signal });
        if (!controller.signal.aborted) setDirectoryResult({ query, rows: data });
      } catch {
        if (!controller.signal.aborted) setDirectoryResult({ query, rows: [], failed: true });
      }
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [query, directoryRevision]);

  const directoryGuests = useMemo(() => {
    const byId = new Map(guests.map(guest => [guest.id, guest]));
    if (query && directoryResult?.query === query) {
      for (const guest of directoryResult.rows) byId.set(guest.id, guest);
    }
    return Array.from(byId.values());
  }, [guests, query, directoryResult]);

  const filteredGuests = useMemo(() => {
    if (!searchQuery) return guests;
    const q = searchQuery.toLowerCase();
    return directoryGuests.filter(g => {
      if (searchField === 'all' && directoryResult?.query === query && directoryResult.rows.some(row => row.id === g.id)) return true;
      if (searchField === 'name' || searchField === 'all') {
        if ((g.name || '').toLowerCase().includes(q)) return true;
      }
      if (searchField === 'phone' || searchField === 'all') {
        if ((g.phone || '').includes(q)) return true;
      }
      if (searchField === 'email' || searchField === 'all') {
        if ((g.email || '').toLowerCase().includes(q)) return true;
      }
      if (searchField === 'id' || searchField === 'all') {
        if ((g.id_number || g.passport_number || '').includes(q)) return true;
      }
      return false;
    });
  }, [guests, searchQuery, searchField, directoryGuests, directoryResult, query]);

  const searchFilters = [
    { key: 'all', label: tc('all') },
    { key: 'name', label: tc('name') },
    { key: 'phone', label: tc('phone') },
    { key: 'email', label: tc('email') },
    { key: 'id', label: tc('idNumber') },
  ];

  const mergeGuests = async () => {
    if (!mergeGuest1 || !mergeGuest2 || mergeGuest1 === mergeGuest2 || mergeSaving) return;
    setMergeSaving(true);
    const confirmed = await confirmDialog({
      title: tc('mergeTitle'),
      message: 'İkinci misafir profili arşivlenecek; rezervasyonları ve folyoları ana profile taşınacak. Tercihler birleştirilir. İletişim izinleri kayıtlı alıcıda kalır.',
      confirmText: tc('merge'),
      variant: 'danger',
    });
    if (!confirmed) {
      setMergeSaving(false);
      return;
    }

    try {
      await axios.post(`/cross-property/guests/${mergeGuest1}/merge`, {
        target_guest_id: mergeGuest2,
      });
      toast.success('Misafir profilleri birleştirildi');
      setShowMergeDialog(false);
      setMergeGuest1('');
      setMergeGuest2('');
      setDirectoryResult(null);
      setDirectoryRevision(value => value + 1);
      await onGuestsChanged?.();
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Misafir profilleri birleştirilemedi'));
    } finally {
      setMergeSaving(false);
    }
  };

  const savePreferences = async () => {
    if (!selectedGuestForPref?.id || preferencesSaving) return;
    setPreferencesSaving(true);
    try {
      await axios.patch(`/pms/guests/${selectedGuestForPref.id}/preferences`, {
        preferences,
        preference_notes: preferences.notes || '',
      });
      toast.success('Misafir tercihleri kaydedildi');
      setShowPreferencesDialog(false);
      setDirectoryResult(null);
      setDirectoryRevision(value => value + 1);
      await onGuestsChanged?.();
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || 'Misafir tercihleri kaydedilemedi'));
    } finally {
      setPreferencesSaving(false);
    }
  };

  return (
    <TabsContent value="guests" className="space-y-4">
      <div className="flex justify-between items-center">
        <h2 className="text-2xl font-semibold" data-testid="guests-tab-title">{tc('title')} ({guests.length})</h2>
        <div className="flex gap-2">
          <Button variant="outline" onClick={() => navigate("/profile-udf")} data-testid="btn-go-profile-udf">
            <Settings className="w-4 h-4 mr-2" /> {t("cm.components_pms_GuestsTab.profil_ozel_alanlari_udf", "Profil Özel Alanları (UDF)")}
          </Button>
          <Button variant="outline" onClick={() => setShowMergeDialog(true)}>
            <Merge className="w-4 h-4 mr-2" /> {tc('mergeGuests')}
          </Button>
          <Button onClick={() => setOpenDialog('guest')} data-testid="add-guest-btn">
            <Plus className="w-4 h-4 mr-2" /> {tc('newGuest')}
          </Button>
        </div>
      </div>

      <div className="flex gap-2">
        <div className="relative flex-1">
          <Search className="w-4 h-4 absolute left-3 top-2.5 text-gray-400" />
          <Input className="pl-9" placeholder={tc('searchPlaceholder')}
            value={searchQuery} onChange={e => setSearchQuery(e.target.value)} />
        </div>
        <div className="flex border rounded-md overflow-hidden">
          {searchFilters.map(f => (
            <button key={f.key} onClick={() => setSearchField(f.key)}
              className={`px-3 py-1.5 text-xs transition ${searchField === f.key ? 'bg-blue-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {directoryResult?.query === query && directoryResult.failed && (
        <p role="alert">Tesis genelindeki misafir araması yüklenemedi.</p>
      )}
      {filteredGuests.length === 0 ? (
        <Card className="border-dashed">
          <CardContent className="py-8 text-center text-gray-400">
            <User className="w-10 h-10 mx-auto mb-2 opacity-30" />
            <p>{searchQuery ? tc('noMatch') : tc('noGuests')}</p>
          </CardContent>
        </Card>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {filteredGuests.map((guest) => (
            <Card key={guest.id} data-testid={`guest-card-${guest.id}`} className="hover:shadow-md transition">
              <CardHeader className="pb-2">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <div className="w-8 h-8 bg-teal-600 text-white rounded-full flex items-center justify-center text-sm font-bold">
                      {(guest.name || 'M')[0]?.toUpperCase()}
                    </div>
                    <div>
                      <CardTitle className="text-base flex items-center gap-1">
                        {guest.name}
                        {guest.vip_status && <Star className="w-3.5 h-3.5 text-amber-500 fill-amber-500" />}
                      </CardTitle>
                      {guest.total_stays > 1 && (
                        <Badge variant="outline" className="text-[9px] h-4 mt-0.5">
                          <UserCheck className="w-2.5 h-2.5 mr-0.5" /> {guest.total_stays}. {tc('stayCount')}
                        </Badge>
                      )}
                    </div>
                  </div>
                  <Button size="sm" variant="outline"
                    onClick={() => { setSelectedGuest360(guest.id); loadGuest360(guest.id); }}
                    data-testid={`guest-profile-btn-${guest.id}`}>
                    <User className="w-4 h-4 mr-1" /> {tc('viewProfile').split(' ')[0]}
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-2 text-sm">
                <div className="space-y-1.5">
                  {guest.email && (
                    <div className="flex items-center gap-2 text-gray-600">
                      <Mail className="w-3.5 h-3.5 text-gray-400" /> <span className="text-xs">{guest.email}</span>
                    </div>
                  )}
                  {guest.phone && (
                    <div className="flex items-center gap-2 text-gray-600">
                      <Phone className="w-3.5 h-3.5 text-gray-400" /> <span className="text-xs">{guest.phone}</span>
                    </div>
                  )}
                  {(guest.id_number || guest.passport_number) && (
                    <div className="flex items-center gap-2 text-gray-600">
                      <CreditCard className="w-3.5 h-3.5 text-gray-400" /> <span className="text-xs">{guest.id_number || guest.passport_number}</span>
                    </div>
                  )}
                  {guest.address && (
                    <div className="flex items-center gap-2 text-gray-600">
                      <MapPin className="w-3.5 h-3.5 text-gray-400" /> <span className="text-xs truncate">{guest.address}</span>
                    </div>
                  )}
                </div>
                <div className="grid grid-cols-2 gap-2 pt-2 border-t min-w-0">
                  <Button size="sm" variant="outline" className="col-span-2 w-full h-8 text-xs min-w-0"
                    onClick={() => { setNewBooking(prev => ({ ...prev, guest_id: guest.id, guest_profile: guest, guest_phone: guest.phone || '' })); setOpenDialog('booking'); }}
                    data-testid={`guest-new-booking-btn-${guest.id}`}>
                    <Plus className="w-3 h-3 mr-1" /> {tc('newBookingFor')}
                  </Button>
                  <Button size="sm" variant="outline" className="w-full h-8 px-2 text-xs min-w-0 whitespace-nowrap"
                    onClick={() => { setSelectedGuestForPref(guest); setPreferences(guest.preferences || {}); setShowPreferencesDialog(true); }}>
                    <Settings className="w-3 h-3 mr-1" /> {tc('preferencesBtn')}
                  </Button>
                  <Button size="sm" variant="outline" className="w-full h-8 px-2 text-xs min-w-0 whitespace-nowrap"
                    onClick={() => { setSelectedGuest360(guest.id); loadGuest360(guest.id, 'history'); }}
                    data-testid={`guest-history-btn-${guest.id}`}>
                    <History className="w-3 h-3 mr-1" /> Geçmiş
                  </Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      <Dialog open={showMergeDialog} onOpenChange={setShowMergeDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2"><Merge className="w-5 h-5" /> {tc('mergeTitle')}</DialogTitle>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <p className="text-sm text-gray-500">{tc('mergeDesc')}</p>
            <div>
              <Label>{tc('guest1')}</Label>
              <select className="w-full border rounded-md p-2 text-sm" value={mergeGuest1} onChange={e => setMergeGuest1(e.target.value)}>
                <option value="">---</option>
                {directoryGuests.map(g => <option key={g.id} value={g.id}>{g.name} - {g.email || g.phone || '-'}</option>)}
              </select>
            </div>
            <div>
              <Label>{tc('guest2')}</Label>
              <select className="w-full border rounded-md p-2 text-sm" value={mergeGuest2} onChange={e => setMergeGuest2(e.target.value)}>
                <option value="">---</option>
                {directoryGuests.filter(g => g.id !== mergeGuest1).map(g => <option key={g.id} value={g.id}>{g.name} - {g.email || g.phone || '-'}</option>)}
              </select>
            </div>
            <Button className="w-full" disabled={!mergeGuest1 || !mergeGuest2 || mergeSaving}
              onClick={mergeGuests}>
              <Merge className="w-4 h-4 mr-2" /> {tc('merge')}
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={showPreferencesDialog} onOpenChange={setShowPreferencesDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2"><Settings className="w-5 h-5" /> {tc('preferences')} - {selectedGuestForPref?.name}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label>{tc('pillowType')}</Label>
                <select className="w-full border rounded-md p-2 text-sm" value={preferences.pillow_type || ''} onChange={e => setPreferences(p => ({ ...p, pillow_type: e.target.value }))}>
                  <option value="">-</option>
                  <option value="soft">Soft</option>
                  <option value="firm">Firm</option>
                  <option value="memory">Memory Foam</option>
                  <option value="feather">Feather</option>
                </select>
              </div>
              <div>
                <Label>{tc('roomTemp')}</Label>
                <select className="w-full border rounded-md p-2 text-sm" value={preferences.room_temperature || ''} onChange={e => setPreferences(p => ({ ...p, room_temperature: e.target.value }))}>
                  <option value="">-</option>
                  <option value="cold">18-20°C</option>
                  <option value="normal">21-23°C</option>
                  <option value="warm">24-26°C</option>
                </select>
              </div>
              <div>
                <Label>{tc('floorPref')}</Label>
                <select className="w-full border rounded-md p-2 text-sm" value={preferences.floor_preference || ''} onChange={e => setPreferences(p => ({ ...p, floor_preference: e.target.value }))}>
                  <option value="">-</option>
                  <option value="low">{interfaceLabel("common.low", "Low")}</option>
                  <option value="high">{interfaceLabel("common.high", "High")}</option>
                  <option value="any">Any</option>
                </select>
              </div>
              <div>
                <Label>{tc('newspaper')}</Label>
                <select className="w-full border rounded-md p-2 text-sm" value={preferences.newspaper || ''} onChange={e => setPreferences(p => ({ ...p, newspaper: e.target.value }))}>
                  <option value="">-</option>
                  <option value="hurriyet">Hurriyet</option>
                  <option value="sabah">Sabah</option>
                  <option value="milliyet">Milliyet</option>
                  <option value="financial_times">Financial Times</option>
                </select>
              </div>
            </div>
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <input type="checkbox" checked={preferences.extra_towels || false} onChange={e => setPreferences(p => ({ ...p, extra_towels: e.target.checked }))} />
                <span className="text-sm">{tc('extraTowels')}</span>
              </div>
              <div className="flex items-center gap-2">
                <input type="checkbox" checked={preferences.late_checkout_preferred || false} onChange={e => setPreferences(p => ({ ...p, late_checkout_preferred: e.target.checked }))} />
                <span className="text-sm">{tc('lateCheckout')}</span>
              </div>
            </div>
            <div>
              <Label>{tc('notes')}</Label>
              <Textarea value={preferences.notes || ''} onChange={e => setPreferences(p => ({ ...p, notes: e.target.value }))} rows={2} />
            </div>
            <Button className="w-full" disabled={preferencesSaving} onClick={savePreferences}>
              {tc('save')}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </TabsContent>
  );
};

export default GuestsTab;
