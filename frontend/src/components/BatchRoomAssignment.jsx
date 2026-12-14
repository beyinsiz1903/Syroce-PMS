import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import apiErrorText from '@/utils/apiErrorText';

const endpoint = '/pms/arrivals/room-assignment';
const emptyPreferences = { preferred_floor: '', room_view: '', bed_type: '', required_amenities: '', estimated_arrival_time: '' };

export default function BatchRoomAssignment({ onClose, initialDay, bookingId, arrivals, onApplied }) {
  const { t } = useTranslation();
  const translate = (key, args) => t(`arrivalRoomAssignment.${key}`, args);
  const [day, setDay] = useState(initialDay);
  const [includeNotReady, setIncludeNotReady] = useState(false);
  const [turnover, setTurnover] = useState(90);
  const [offset, setOffset] = useState(0);
  const [plan, setPlan] = useState(null);
  const [selected, setSelected] = useState([]);
  const [dayArrivals, setDayArrivals] = useState(null);
  const [outcomes, setOutcomes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [preferences, setPreferences] = useState(null);
  const [preferencesDirty, setPreferencesDirty] = useState(false);
  const lock = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const run = async action => {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (e) {
      if (mounted.current) setError(apiErrorText(e, translate('requestFailed')));
    } finally {
      lock.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  const reset = () => {
    setPlan(null);
    setDayArrivals(null);
    setSelected([]);
    setOutcomes(null);
    setError('');
    setOffset(0);
    setPreferencesDirty(false);
  };

  const preview = (nextOffset = offset) => run(async () => {
    const [{ data }, names] = await Promise.all([
      axios.get(endpoint, { params: {
        arrival_date: day, include_not_ready: includeNotReady, booking_id: bookingId || undefined,
        ...(nextOffset > 0 && { offset: nextOffset }),
        ...(includeNotReady && turnover !== 90 && { turnover_buffer_minutes: turnover }),
      } }),
      day !== initialDay ? axios.get('/pms/arrivals', { params: { start_date: day, end_date: day, limit: 500 } }).catch(() => null) : null,
    ]);
    if (!mounted.current) return;
    setPlan(data);
    setOffset(nextOffset);
    if (bookingId) {
      const saved = data.room_planning_preferences || {};
      setPreferences({
        ...emptyPreferences, ...saved,
        required_amenities: (saved.required_amenities || []).join(', '),
        estimated_arrival_time: (saved.estimated_arrival_time || '').slice(0, 5),
      });
      setPreferencesDirty(false);
    }
    setDayArrivals(names?.data?.bookings || null);
    setOutcomes(null);
    setSelected(data.rows.filter(row => row.status === 'proposed').map(row => row.booking_id));
  });

  const apply = () => run(async () => {
    const assignments = plan.rows.filter(row => selected.includes(row.booking_id))
      .map(row => ({ booking_id: row.booking_id, room_id: row.room_id }));
    const { data } = await axios.post(endpoint, {
      arrival_date: day, include_not_ready: includeNotReady, assignments,
      ...(includeNotReady && turnover !== 90 && { turnover_buffer_minutes: turnover }),
    });
    if (mounted.current) setOutcomes(data.rows);
    onApplied();
  });

  const savePreferences = event => {
    event.preventDefault();
    run(async () => {
      await axios.put(`/pms/arrivals/${encodeURIComponent(bookingId)}/room-planning-preferences`, {
        preferred_floor: preferences.preferred_floor === '' || preferences.preferred_floor == null ? null : Number(preferences.preferred_floor),
        room_view: preferences.room_view || null,
        bed_type: preferences.bed_type || null,
        required_amenities: preferences.required_amenities.split(',').map(value => value.trim()).filter(Boolean),
        estimated_arrival_time: preferences.estimated_arrival_time || null,
      }, { params: { arrival_date: day } });
      reset();
    });
  };

  const rows = outcomes || plan?.rows;
  const selectable = plan?.rows.filter(row => row.status === 'proposed').map(row => row.booking_id) || [];
  const guests = new Map((dayArrivals || arrivals).map(row => [row.id, row.guest_name]));
  return (
    <Dialog open onOpenChange={open => { if (!open && !lock.current) onClose(); }}>
      <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{translate(bookingId ? 'singleTitle' : 'title')}</DialogTitle>
          <DialogDescription>{translate('description')}</DialogDescription>
        </DialogHeader>
        <form className="flex flex-wrap items-end gap-3" onSubmit={event => { event.preventDefault(); preview(0); }}>
          <label className="space-y-1 text-sm">
            <span>{translate('arrivalDay')}</span>
            <Input type="date" required value={day} disabled={busy || !!bookingId} onChange={event => { setDay(event.target.value); reset(); }} />
          </label>
          <label className="flex min-h-10 items-center gap-2 text-sm">
            <input type="checkbox" checked={includeNotReady} disabled={busy} onChange={event => { setIncludeNotReady(event.target.checked); reset(); }} />
            {translate('includeNotReady')}
          </label>
          {includeNotReady && <label className="space-y-1 text-sm">
            <span>{translate('bufferMinutes')}</span>
            <Input type="number" min={0} max={360} required value={turnover} disabled={busy}
              onChange={event => { setTurnover(event.target.value === '' ? '' : Number(event.target.value)); reset(); }} />
          </label>}
          <Button variant="outline" type="submit" disabled={!day || busy}>{translate('preview')}</Button>
        </form>
        {bookingId && preferences && !outcomes && (
          <details className="rounded-md border p-3 text-sm">
            <summary className="cursor-pointer font-medium">{translate('preferences')}</summary>
            <form className="mt-3 flex flex-wrap items-end gap-3" onSubmit={savePreferences}>
              {Object.keys(emptyPreferences).map(key => (
                <label key={key} className="space-y-1">
                  <span>{translate(key)}</span>
                  <Input value={preferences[key] ?? ''} disabled={busy}
                    type={key === 'preferred_floor' ? 'number' : key === 'estimated_arrival_time' ? 'time' : 'text'}
                    onChange={event => {
                      setPreferences({ ...preferences, [key]: event.target.value });
                      setPreferencesDirty(true);
                    }} />
                </label>
              ))}
              <Button type="submit" size="sm" disabled={busy || !preferencesDirty}>{translate('savePreferences')}</Button>
            </form>
          </details>
        )}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {plan?.has_more && !outcomes && <p className="text-sm text-muted-foreground">{translate('limit')}</p>}
        {rows?.length === 0 && <p role="status" className="text-sm text-muted-foreground">{translate('empty')}</p>}
        {!!rows?.length && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="border-b">
                <tr>
                  {!outcomes && <th className="p-2"><input type="checkbox" aria-label={translate('selectAll')} checked={selectable.length > 0 && selected.length === selectable.length} disabled={busy || !selectable.length} onChange={e => setSelected(e.target.checked ? selectable : [])} /></th>}
                  <th scope="col" className="p-2">{translate('reservation')}</th>
                  <th scope="col" className="p-2">{translate('room')}</th>
                  <th scope="col" className="p-2">{translate('result')}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(row => {
                  const name = guests.get(row.booking_id) || row.booking_id.slice(0, 8).toUpperCase();
                  return (
                    <tr key={row.booking_id} className="border-b">
                      {!outcomes && <td className="p-2"><input type="checkbox" aria-label={translate('selectReservation', { name })} checked={selected.includes(row.booking_id)} disabled={busy || row.status !== 'proposed'} onChange={e => setSelected(prev => e.target.checked ? [...prev, row.booking_id] : prev.filter(id => id !== row.booking_id))} /></td>}
                      <td className="p-2">{name}{row.room_type && <span className="block text-xs text-muted-foreground">{row.room_type}</span>}</td>
                      <td className="p-2">{row.room_number || '—'}</td>
                      <td className="p-2">
                        {translate(row.planned_turnover ? 'plannedTurnover' : row.status === 'proposed' && !row.room_ready ? 'notReady' : row.status)}
                        {!!row.matched_preferences?.length && <span className="block text-xs text-muted-foreground">
                          {row.matched_preferences.map(reason => translate(reason)).join(' · ')}
                        </span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={onClose}>{translate('close')}</Button>
          {offset > 0 && !outcomes && <Button variant="outline" disabled={busy} onClick={() => preview(Math.max(0, offset - 100))}>{translate('previous')}</Button>}
          {plan?.has_more && !outcomes && <Button variant="outline" disabled={busy} onClick={() => preview(plan.next_offset || offset + 100)}>{translate('next')}</Button>}
          {!!selected.length && !outcomes && <Button disabled={busy || preferencesDirty} onClick={apply}>{translate('apply', { count: selected.length })}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
