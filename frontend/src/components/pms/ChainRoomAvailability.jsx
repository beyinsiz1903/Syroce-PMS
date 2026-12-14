import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';
import ChainReservationForm from './ChainReservationForm';

export default function ChainRoomAvailability({ day, onClose, canCreate }) {
  const { t } = useTranslation();
  const label = (key, options) => t(`chainRoomAvailability.${key}`, options);
  const [form, setForm] = useState({ check_in: day, check_out: '', guests: '2' });
  const [properties, setProperties] = useState(null);
  const [selectedProperty, setSelectedProperty] = useState(null);
  const [chainBookingEnabled, setChainBookingEnabled] = useState(false);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  const [reservationSaving, setReservationSaving] = useState(false);

  async function search(event) {
    event.preventDefault();
    if (loading || reservationSaving) return;
    setError(false);
    setProperties(null);
    setSelectedProperty(null);
    setLoading(true);
    try {
      const { data } = await axios.post('/platform/multi-property/search-availability', { ...form, guests: Number(form.guests) });
      setProperties(data.properties);
      setChainBookingEnabled(Boolean(data.chain_booking_enabled));
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !reservationSaving) onClose(); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{label('title')}</DialogTitle>
          <DialogDescription>{label('description')}</DialogDescription>
        </DialogHeader>
        <form className="grid items-end gap-3 sm:grid-cols-4" onSubmit={search}>
          {Object.entries(form).map(([field, value]) => (
            <label key={field} className="space-y-1 text-sm">
              <span>{label(field)}</span>
              <Input type={field === 'guests' ? 'number' : 'date'} required value={value}
                min={field === 'guests' ? 1 : field === 'check_out' ? form.check_in || undefined : undefined}
                max={field === 'guests' ? 100 : undefined}
                disabled={loading || reservationSaving}
                onChange={event => { setForm({ ...form, [field]: event.target.value }); setProperties(null); setSelectedProperty(null); setError(false); }} />
            </label>
          ))}
          <Button disabled={loading || reservationSaving || !form.check_out || form.check_out <= form.check_in}>{label(loading ? 'loading' : 'search')}</Button>
        </form>
        {error && <p role="alert" className="text-sm text-destructive">{label('error')}</p>}
        {properties?.length === 0 && <p role="status" className="text-sm text-muted-foreground">{label('empty')}</p>}
        <ul className="space-y-2 empty:hidden">
          {properties?.map(property => (
            <li className="rounded-md border p-3" key={property.property_id}>
              <p className="font-semibold">{property.property_name}</p>
              <p className="text-sm">{label('rooms', { count: property.available_rooms })} · {property.room_types.join(', ')}</p>
              {property.pending_room_assignments > 0 && (
                <p className="text-sm text-muted-foreground">{label('pending', { count: property.pending_room_assignments })}</p>
              )}
              {property.currency && property.min_rate > 0 && <p className="text-sm text-muted-foreground">
                {label('estimate', { amount: formatCurrency(property.min_rate, property.currency) })}
              </p>}
              {canCreate && chainBookingEnabled && <Button size="sm" variant="outline" className="mt-2"
                disabled={reservationSaving} onClick={() => setSelectedProperty(property)}>{label('reserve')}</Button>}
            </li>
          ))}
        </ul>
        {selectedProperty && <ChainReservationForm key={selectedProperty.property_id} property={selectedProperty}
          stay={form} onSavingChange={setReservationSaving} onClose={() => setSelectedProperty(null)} />}
      </DialogContent>
    </Dialog>
  );
}
