import { useEffect, useState } from 'react';
import axios from 'axios';
import { useTranslation } from 'react-i18next';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';

const priorities = Array.from({ length: 10 }, (_, index) => index + 1);

export default function ArrivalQueue({ housekeeping = false, onClose, onOpenBooking }) {
  const { t } = useTranslation();
  const label = (key, values) => t(`arrivalQueue.${key}`, values);
  const [rows, setRows] = useState(null);
  const [readError, setReadError] = useState(false);
  const [writeError, setWriteError] = useState('');
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (pending) return;
    const controller = new AbortController();
    const endpoint = housekeeping ? '/housekeeping/arrival-queue' : '/rooms/queue/list';

    async function refresh() {
      try {
        const { data } = await axios.get(endpoint, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setRows(data.queue);
        setReadError(false);
      } catch {
        if (!controller.signal.aborted) setReadError(true);
      }
    }

    void refresh();
    const interval = setInterval(refresh, 30000);
    return () => {
      controller.abort();
      clearInterval(interval);
    };
  }, [housekeeping, pending, revision]);

  async function change(write, row, priority) {
    if (pending || readError) return;
    setPending(true);
    setWriteError('');
    try {
      if (write === 'priority') {
        await axios.post('/rooms/queue/assign-priority', null, { params: { queue_id: row.id, priority } });
      } else if (write === 'handover') {
        await axios.post('/rooms/queue/notify-guest', null, {
          params: { queue_id: row.id, room_number: row.room_number, in_person: true },
        });
      } else {
        await axios.delete(`/rooms/queue/${encodeURIComponent(row.id)}`);
      }
    } catch {
      setWriteError(write);
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !pending) onClose(); }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>{label(housekeeping ? 'housekeepingTitle' : 'title')}</DialogTitle>
          <DialogDescription>{label(housekeeping ? 'housekeepingDescription' : 'description')}</DialogDescription>
        </DialogHeader>
        <div className="flex items-center justify-between gap-2">
          <div aria-live="polite" className="text-sm text-muted-foreground">
            {readError ? label('readError') : rows ? label('count', { count: rows.length }) : label('loading')}
          </div>
          <Button size="sm" variant="outline" disabled={pending} onClick={() => setRevision(value => value + 1)}>{label('refresh')}</Button>
        </div>
        {writeError && <p role="alert" className="text-sm text-destructive">{label('writeError')}</p>}
        {rows?.length === 0 && !readError && <p className="text-sm text-muted-foreground">{label(housekeeping ? 'housekeepingEmpty' : 'empty')}</p>}
        {rows?.length > 0 && <ul className="divide-y rounded-md border">
          {rows.map(row => (
            <li key={row.id} className="flex flex-wrap items-center justify-between gap-3 p-3">
              <div className="min-w-0">
                <div className="break-words font-medium">
                  {housekeeping ? label('room', { room: row.room_number }) : row.guest_name || label('guest')}
                </div>
                <div className="break-words text-sm text-muted-foreground">
                  {[
                    !housekeeping && row.room_number && label('room', { room: row.room_number }),
                    row.room_type, label(row.room_state),
                  ].filter(Boolean).join(' · ')}
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {row.wait_minutes != null && <Badge variant="outline">{label('wait', { count: row.wait_minutes })}</Badge>}
                {housekeeping ? (
                  <Badge variant={row.priority <= 2 ? 'secondary' : 'outline'}>{label('priorityValue', { value: row.priority })}</Badge>
                ) : (
                  <>
                    <label className="flex items-center gap-1.5 text-sm">
                      <span>{label('priority')}</span>
                      <select className="rounded-md border bg-background px-2 py-1" value={row.priority} disabled={pending || readError}
                        onChange={event => change('priority', row, Number(event.target.value))}>
                        {priorities.map(value => <option key={value} value={value}>{value}</option>)}
                      </select>
                    </label>
                    {row.room_state === 'ready' && (
                      row.informed_in_person ? <Badge variant="secondary">{label('informed')}</Badge> :
                        row.room_number && <Button size="sm" variant="outline" disabled={pending || readError} onClick={() => change('handover', row)}>{label('informInPerson')}</Button>
                    )}
                    {onOpenBooking && <Button size="sm" variant="outline" disabled={pending} onClick={() => onOpenBooking(row.booking_id)}>{label('openBooking')}</Button>}
                    <Button size="sm" variant="ghost" disabled={pending || readError} onClick={() => change('remove', row)}>{label('remove')}</Button>
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>}
      </DialogContent>
    </Dialog>
  );
}
