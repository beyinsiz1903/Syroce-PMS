import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import apiErrorText from '@/utils/apiErrorText';

const endpoint = '/pms/arrivals/room-assignment';

export default function BatchRoomAssignment({ onClose, initialDay, bookingId, arrivals, onApplied }) {
  const { t } = useTranslation();
  const translate = (key, args) => t(`arrivalRoomAssignment.${key}`, args);
  const [day, setDay] = useState(initialDay);
  const [includeNotReady, setIncludeNotReady] = useState(false);
  const [plan, setPlan] = useState(null);
  const [selected, setSelected] = useState([]);
  const [dayArrivals, setDayArrivals] = useState(null);
  const [outcomes, setOutcomes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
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
  };

  const preview = () => run(async () => {
    const [{ data }, names] = await Promise.all([
      axios.get(endpoint, { params: { arrival_date: day, include_not_ready: includeNotReady, booking_id: bookingId || undefined } }),
      day !== initialDay ? axios.get('/pms/arrivals', { params: { start_date: day, end_date: day, limit: 500 } }).catch(() => null) : null,
    ]);
    if (!mounted.current) return;
    setPlan(data);
    setDayArrivals(names?.data?.bookings || null);
    setOutcomes(null);
    setSelected(data.rows.filter(row => row.status === 'proposed').map(row => row.booking_id));
  });

  const apply = () => run(async () => {
    const assignments = plan.rows.filter(row => selected.includes(row.booking_id))
      .map(row => ({ booking_id: row.booking_id, room_id: row.room_id }));
    const { data } = await axios.post(endpoint, { arrival_date: day, include_not_ready: includeNotReady, assignments });
    if (mounted.current) setOutcomes(data.rows);
    onApplied();
  });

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
        <form className="flex flex-wrap items-end gap-3" onSubmit={event => { event.preventDefault(); preview(); }}>
          <label className="space-y-1 text-sm">
            <span>{translate('arrivalDay')}</span>
            <Input type="date" required value={day} disabled={busy || !!bookingId} onChange={event => { setDay(event.target.value); reset(); }} />
          </label>
          <label className="flex min-h-10 items-center gap-2 text-sm">
            <input type="checkbox" checked={includeNotReady} disabled={busy} onChange={event => { setIncludeNotReady(event.target.checked); reset(); }} />
            {translate('includeNotReady')}
          </label>
          <Button variant="outline" type="submit" disabled={!day || busy}>{translate('preview')}</Button>
        </form>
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
                      <td className="p-2">{translate(row.status === 'proposed' && !row.room_ready ? 'notReady' : row.status)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={onClose}>{translate('close')}</Button>
          {!!selected.length && !outcomes && <Button disabled={busy} onClick={apply}>{translate('apply', { count: selected.length })}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
