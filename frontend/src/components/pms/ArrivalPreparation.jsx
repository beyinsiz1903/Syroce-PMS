import { useEffect, useState } from 'react';
import axios from 'axios';
import { useTranslation } from 'react-i18next';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';

const paymentStates = ['paid', 'partial', 'pending', 'refunded', 'transferred'];

export default function ArrivalPreparation({ initialDay, onClose, onOpenBooking, onOpenQueue, housekeeping = false, canComplete = false }) {
  const { t } = useTranslation();
  const label = (key, opts) => t(`arrivalPreparation.${key}`, opts);
  const [day, setDay] = useState(initialDay);
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [saving, setSaving] = useState(null);
  const [saveError, setSaveError] = useState(false);
  const [queueError, setQueueError] = useState(false);

  useEffect(() => {
    if (!day && !housekeeping) return;
    const controller = new AbortController();
    axios.get(housekeeping ? '/housekeeping/arrival-preparation' : '/pms/arrivals/preparation', {
      params: housekeeping ? { offset } : { arrival_date: day, offset },
      signal: controller.signal,
    }).then(({ data }) => {
      if (!controller.signal.aborted) setResult(data);
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    });
    return () => controller.abort();
  }, [day, offset, refresh, housekeeping]);

  function updateDay(event) {
    setResult(null);
    setError(false);
    setOffset(0);
    setDay(event.target.value);
  }

  function changePage(page) {
    setResult(null);
    setError(false);
    setOffset(page);
    setRefresh(value => value + 1);
  }

  async function complete(item) {
    if (saving) return;
    setSaving(item.booking_id);
    setSaveError(false);
    try {
      const { data } = await axios.put(`/housekeeping/arrival-preparation/${encodeURIComponent(item.booking_id)}`,
        { room_id: item.room_id, pillow_type: item.pillow_type });
      setResult(previous => ({ ...previous, items: previous.items.map(row => row.booking_id === data.booking_id ? data : row) }));
    } catch {
      setSaveError(true);
    } finally {
      setSaving(null);
    }
  }

  async function queueArrival(item) {
    if (saving) return;
    setSaving(item.booking_id);
    setQueueError(false);
    try {
      await axios.post('/rooms/queue/add', { booking_id: item.booking_id });
      setResult(previous => previous && {
        ...previous,
        items: previous.items.map(row => row.booking_id === item.booking_id ? { ...row, queued: true } : row),
      });
    } catch {
      setQueueError(true);
    } finally {
      setSaving(null);
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle>{label('title')}</DialogTitle>
          <DialogDescription>{label(housekeeping ? 'housekeepingDescription' : 'description')}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap items-end gap-3">
          {!housekeeping && <div className="space-y-1">
            <Label htmlFor="arrival-prep-day">{label('day')}</Label>
            <Input id="arrival-prep-day" type="date" value={day} disabled={Boolean(saving)} onChange={updateDay} />
          </div>}
          {onOpenQueue && <Button variant="outline" disabled={Boolean(saving)} onClick={onOpenQueue}>{t('arrivalQueue.title')}</Button>}
          <Button variant="outline" onClick={() => changePage(offset)} disabled={(!day && !housekeeping) || Boolean(saving)}>{label('refresh')}</Button>
        </div>
        <div aria-live="polite">
          {error && <p role="alert" className="text-sm text-destructive">{label('error')}</p>}
          {queueError && <p role="alert" className="text-sm text-destructive">{t('arrivalQueue.addError')}</p>}
          {saveError && <p role="alert" className="text-sm text-destructive">{label('saveError')}</p>}
          {!error && (day || housekeeping) && !result && <p className="text-sm text-muted-foreground">{label('loading')}</p>}
          {result?.items?.length === 0 && <p className="text-sm text-muted-foreground">{label(housekeeping ? 'housekeepingEmpty' : 'empty')}</p>}
        </div>
        <ul className="divide-y rounded-md border empty:hidden">
          {housekeeping && result?.items?.map(item => (
            <li key={item.booking_id} className="flex flex-wrap items-center justify-between gap-3 p-3">
              <p className="font-medium">{label('roomNumber', { room: item.room_number || '—' })}</p>
              <span>{t('guestRoomPreferences.pillow_type')} · {t(`guestRoomPreferences.${item.pillow_type}`)}</span>
              {item.completed ? <Badge variant="secondary">{label('prepared')}</Badge> : canComplete && (
                <Button disabled={Boolean(saving)} size="sm" onClick={() => complete(item)}>{label('markPrepared')}</Button>
              )}
            </li>
          ))}
          {!housekeeping && result?.items?.map(item => (
            <li key={item.booking_id} className="flex flex-wrap items-center justify-between gap-3 p-3">
              <div className="min-w-0">
                <p className="break-words font-medium">{item.guest_name || label('guest')}</p>
                <p className="break-words text-sm text-muted-foreground">
                  {[item.arrival_time || label('noEta'), item.room_number, item.room_type, item.group_id && label('group')].filter(Boolean).join(' · ')}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                <Badge variant={item.room_state === 'ready' ? 'secondary' : 'outline'}>{label(item.room_state)}</Badge>
                <Badge variant="outline">{label(item.online_precheck ? 'prechecked' : 'noPrecheck')}</Badge>
                <Badge variant="outline">{label('occupants', { count: item.occupants_registered, expected: item.occupants_expected })}</Badge>
                <Badge variant="outline">{label('kbs', { count: item.kbs_receipts })}</Badge>
                {item.pillow_type && <Badge variant="outline">{t('guestRoomPreferences.pillow_type')} · {t(`guestRoomPreferences.${item.pillow_type}`)}</Badge>}
                {item.queued && <Badge variant="secondary">{t('arrivalQueue.queued')}</Badge>}
                {item.pillow_prepared && <Badge variant="secondary">{label('prepared')}</Badge>}
                {paymentStates.includes(item.payment_status) && <Badge variant="outline">{label(`payment.${item.payment_status}`)}</Badge>}
              </div>
              {onOpenQueue && day === initialDay && item.room_state !== 'ready' && !item.queued &&
                <Button variant="outline" size="sm" disabled={Boolean(saving)} onClick={() => queueArrival(item)}>{t('arrivalQueue.add')}</Button>}
              {onOpenBooking && <Button variant="outline" size="sm" onClick={() => onOpenBooking(item.booking_id)}>{label('booking')}</Button>}
            </li>
          ))}
        </ul>
        {(offset > 0 || result?.next_offset != null) && (
          <div className="flex justify-between">
            <Button variant="outline" disabled={offset === 0 || Boolean(saving)} onClick={() => changePage(Math.max(0, offset - 100))}>{label('previous')}</Button>
            <Button variant="outline" disabled={result?.next_offset == null || Boolean(saving)} onClick={() => changePage(result.next_offset)}>{label('next')}</Button>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
