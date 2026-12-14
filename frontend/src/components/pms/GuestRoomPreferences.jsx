import { useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { useTranslation } from 'react-i18next';

const options = {
  floor_preference: ['low_floor', 'middle_floor', 'high_floor'],
  room_view: ['sea', 'city', 'garden', 'mountain'],
  bed_type: ['king', 'queen', 'twin'],
  pillow_type: ['soft', 'firm', 'hypoallergenic', 'feather'],
};

export default function GuestRoomPreferences({ guestId, initial, onClose, onSaved }) {
  const { t } = useTranslation();
  const [values, setValues] = useState(Object.fromEntries(Object.entries(options).map(([field, choices]) => [
    field, choices.includes(initial?.[field]) ? initial[field] : '',
  ])));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);

  async function save(event) {
    event.preventDefault();
    if (saving) return;
    setError(false);
    setSaving(true);
    try {
      await axios.put(`/crm/guest/${encodeURIComponent(guestId)}/room-preferences`,
        Object.fromEntries(Object.entries(values).map(([field, value]) => [field, value || null])));
    } catch {
      setError(true);
      return;
    } finally {
      setSaving(false);
    }
    onSaved();
  }

  return (
    <section className="space-y-2 rounded-md border p-4">
      <h3 className="font-semibold">{t('guestRoomPreferences.title')}</h3>
      <p className="text-sm text-muted-foreground">{t('guestRoomPreferences.hint')}</p>
      <form onSubmit={save} className="grid gap-3 sm:grid-cols-2">
        {Object.entries(options).map(([field, choices]) => (
          <label key={field} className="space-y-1 text-sm">
            <span>{t(`guestRoomPreferences.${field}`)}</span>
            <select className="block w-full rounded-md border bg-background p-2" value={values[field]} disabled={saving}
              onChange={event => setValues(prev => ({ ...prev, [field]: event.target.value }))}>
              <option value="">{t('guestRoomPreferences.none')}</option>
              {choices.map(value => <option key={value} value={value}>{t(`guestRoomPreferences.${value}`)}</option>)}
            </select>
          </label>
        ))}
        {error && <p role="alert" className="text-sm text-destructive sm:col-span-2">{t('guestRoomPreferences.error')}</p>}
        <div className="flex flex-wrap gap-2 sm:col-span-2">
          <Button type="submit" disabled={saving}>{t('guestRoomPreferences.save')}</Button>
          <Button type="button" disabled={saving} variant="outline" onClick={onClose}>{t('guestRoomPreferences.close')}</Button>
        </div>
      </form>
    </section>
  );
}
