import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import {
  Heart, Bed, Thermometer, AlertTriangle, Coffee, Save, Gift, Cake, Star, Bell
} from 'lucide-react';
import { useTranslation } from 'react-i18next';

// Seçenekler eskiden Türkçe harfsiz kaydediliyordu ("Yumusak"). Kayıtlı eski
// değer, aynı seçeneğin doğru yazılmış haliyle eşlenir; tercih kaybolmaz.
const foldOption = (value) => String(value || '').toLocaleLowerCase('tr-TR')
  .replace(/[çğıöşü]/g, (c) => ({ ç: 'c', ğ: 'g', ı: 'i', ö: 'o', ş: 's', ü: 'u' })[c])
  .replace('asansordan', 'asansorden');

export const matchPreferenceOption = (options, saved) => {
  if (!saved) return '';
  const wanted = foldOption(saved);
  return options.find((option) => foldOption(option) === wanted) || saved;
};

const PREFERENCE_CATEGORIES = {
  room: {
    label: 'Oda Tercihleri',
    icon: Bed,
    items: [
      { key: 'pillow_type', label: 'Yastık Tipi', options: ['Yumuşak', 'Sert', 'Ortopedik', 'Tüy', 'Anti-Alerjik'] },
      { key: 'bed_type', label: 'Yatak Tercihi', options: ['King', 'Twin', 'Queen', 'Ekstra Yatak'] },
      { key: 'floor_pref', label: 'Kat Tercihi', options: ['Yüksek Kat', 'Alçak Kat', 'Orta Kat', 'Fark Etmez'] },
      { key: 'room_view', label: 'Manzara', options: ['Deniz', 'Havuz', 'Bahçe', 'Şehir', 'Fark Etmez'] },
      { key: 'room_location', label: 'Konum', options: ['Asansöre Yakın', 'Asansörden Uzak', 'Köşe Oda', 'Sessiz Bölge'] },
    ]
  },
  comfort: {
    label: 'Konfor Tercihleri',
    icon: Thermometer,
    items: [
      { key: 'room_temp', label: 'Oda Sıcaklığı', options: ['18°C', '20°C', '22°C', '24°C', '26°C'] },
      { key: 'extra_blanket', label: 'Ekstra Battaniye', options: ['Evet', 'Hayır'] },
      { key: 'bath_amenities', label: 'Banyo Ürünleri', options: ['Standart', 'Premium', 'Hipoalerjenik'] },
      { key: 'towel_pref', label: 'Havlu', options: ['Günlük Değişim', 'Talep Üzerine', 'Çevreci (2 Günde Bir)'] },
    ]
  },
  dining: {
    label: 'Yeme-İçme',
    icon: Coffee,
    items: [
      { key: 'diet', label: 'Diyet', options: ['Normal', 'Vejetaryen', 'Vegan', 'Glutensiz', 'Helal', 'Koşer'] },
      { key: 'breakfast_time', label: 'Kahvaltı Saati', options: ['Erken (06:30)', 'Normal (08:00)', 'Geç (10:00)'] },
      { key: 'minibar_pref', label: 'Minibar', options: ['Dolu', 'Boş', 'Sadece Su', 'Alkolsüz'] },
      { key: 'welcome_drink', label: 'Hoş Geldin İçeceği', options: ['Çay', 'Kahve', 'Meyve Suyu', 'Şampanya', 'Yok'] },
    ]
  },
  special: {
    label: 'Özel Durumlar',
    icon: AlertTriangle,
    items: [
      { key: 'allergies', label: 'Alerjiler', type: 'text', placeholder: 'Fıstık, toz, kedi...' },
      { key: 'medical', label: 'Sağlık Notu', type: 'text', placeholder: 'Özel sağlık durumu...' },
      { key: 'mobility', label: 'Hareket Kısıtlaması', options: ['Yok', 'Tekerlekli Sandalye', 'Yürüme Güçlüğü', 'Görme Engeli'] },
      { key: 'smoking', label: 'Sigara', options: ['İçmez', 'İçer (Balkon)', 'İçer (Dış Alan)'] },
      { key: 'pet', label: 'Evcil Hayvan', options: ['Yok', 'Köpek', 'Kedi', 'Diğer'] },
    ]
  }
};

const GuestPreferences = ({ guest, onSave }) => {
  const { t } = useTranslation();
  const [prefs, setPrefs] = useState(guest?.preferences || {});
  const [notes, setNotes] = useState(guest?.preference_notes || '');
  const [birthday, setBirthday] = useState(guest?.birthday || '');
  const [anniversary, setAnniversary] = useState(guest?.anniversary || '');
  const [vipLevel, setVipLevel] = useState(guest?.vip_level || '');
  const [saving, setSaving] = useState(false);

  const updatePref = (key, value) => setPrefs(prev => ({ ...prev, [key]: value }));

  const savePreferences = async () => {
    setSaving(true);
    try {
      await axios.patch(`/pms/guests/${guest?.id}/preferences`, {
        preferences: prefs,
        preference_notes: notes,
        birthday, anniversary, vip_level: vipLevel
      });
      toast.success('Misafir tercihleri kaydedildi');
      onSave?.({ ...prefs, preference_notes: notes, birthday, anniversary, vip_level: vipLevel });
    } catch {
      toast.error('Tercihler kaydedilemedi');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h3 className="text-lg font-semibold flex items-center gap-2">
          <Heart className="h-5 w-5 text-red-500" /> {t('cm.components_pms_GuestPreferences.misafir_tercihleri')} {guest?.name}
        </h3>
        <Button onClick={savePreferences} disabled={saving}><Save className="h-4 w-4 mr-1" /> {t('cm.components_pms_GuestPreferences.kaydet')}</Button>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm flex items-center gap-2"><Star className="h-4 w-4" /> {t('cm.components_pms_GuestPreferences.vip_ozel_gunler')}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div>
              <Label>VIP Seviyesi</Label>
              <Select value={vipLevel} onValueChange={setVipLevel}>
                <SelectTrigger><SelectValue placeholder="VIP Seviyesi..." /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Normal</SelectItem>
                  <SelectItem value="silver">Silver VIP</SelectItem>
                  <SelectItem value="gold">Gold VIP</SelectItem>
                  <SelectItem value="platinum">Platinum VIP</SelectItem>
                  <SelectItem value="diamond">Diamond VIP</SelectItem>
                  <SelectItem value="owner">Otel Sahibi Misafiri</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label className="flex items-center gap-1"><Cake className="h-3 w-3" /> Doğum Tarihi</Label>
              <Input type="date" value={birthday} onChange={e => setBirthday(e.target.value)} />
            </div>
            <div>
              <Label className="flex items-center gap-1"><Gift className="h-3 w-3" /> Evlilik Yıldönümü</Label>
              <Input type="date" value={anniversary} onChange={e => setAnniversary(e.target.value)} />
            </div>
          </CardContent>
        </Card>

        <Card className="md:col-span-2">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm flex items-center gap-2"><Bell className="h-4 w-4" /> {t('cm.components_pms_GuestPreferences.ozel_notlar')}</CardTitle>
          </CardHeader>
          <CardContent>
            <Textarea
              value={notes}
              onChange={e => setNotes(e.target.value)}
              placeholder={t('cm.components_pms_GuestPreferences.misafir_hakkinda_ozel_notlar_istekler_di')}
              rows={4}
            />
          </CardContent>
        </Card>
      </div>

      {Object.entries(PREFERENCE_CATEGORIES).map(([catKey, cat]) => (
        <Card key={catKey}>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm flex items-center gap-2">
              <cat.icon className="h-4 w-4" /> {cat.label}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
              {cat.items.map(item => (
                <div key={item.key}>
                  <Label className="text-xs">{item.label}</Label>
                  {item.type === 'text' ? (
                    <Input
                      value={prefs[item.key] || ''}
                      onChange={e => updatePref(item.key, e.target.value)}
                      placeholder={item.placeholder}
                      className="h-8 text-sm"
                    />
                  ) : (
                    <Select value={matchPreferenceOption(item.options, prefs[item.key])} onValueChange={v => updatePref(item.key, v)}>
                      <SelectTrigger className="h-8 text-sm"><SelectValue placeholder="Seçin..." /></SelectTrigger>
                      <SelectContent>
                        {item.options.map(opt => <SelectItem key={opt} value={opt}>{opt}</SelectItem>)}
                      </SelectContent>
                    </Select>
                  )}
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      ))}
    </div>
  );
};

export default GuestPreferences;
