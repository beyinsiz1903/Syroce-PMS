import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';

export default function HousekeepingTaskInbox({ user, onRoomUpdated }) {
  const { t } = useTranslation();
  const tr = (key, options) => t(`hkTaskInbox.${key}`, options);
  const client = useQueryClient();
  const queryKey = ['housekeeping-work-inbox', user.tenant_id, user.id];
  const inbox = useQuery({
    queryKey,
    queryFn: async ({ signal }) => (await axios.get('/housekeeping/mobile/work-inbox', { signal })).data,
    refetchInterval: 10000,
  });
  const [draft, setDraft] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const action = useMutation({
    mutationFn: async ({ task, command, target, reason }) => {
      const id = encodeURIComponent(task.id);
      if (command === 'offer') {
        return axios.post(`/housekeeping/tasks/${id}/handoff`, { target_user_id: target, reason });
      }
      if (command === 'start' || command === 'complete') {
        return axios.post(`/housekeeping/mobile/${command}-task/${id}`);
      }
      return axios.post(`/housekeeping/tasks/${id}/handoff/resolve`, null, {
        params: { accept: command === 'accept', offer_id: task.handoff.id },
      });
    },
    onMutate: () => setFeedback(null),
    onSuccess: (_, { command }) => {
      if (command === 'offer') setDraft(null);
      if (command === 'start' || command === 'complete') onRoomUpdated();
      setFeedback({ key: `success.${command}` });
    },
    onError: failure => setFeedback({
      error: true,
      key: [404, 409].includes(failure.response?.status) ? 'changed' : 'actionError',
    }),
    onSettled: () => client.invalidateQueries({ queryKey }),
  });
  const { mine = [], incoming = [], receipts = [], recipients = [] } = inbox.data || {};
  const activeDraft = mine.find(task => task.id === draft?.id && !task.handoff);
  const disabled = action.isPending || inbox.isError;
  const taskLabel = task => tr('taskLabel', {
    room: task.room_number || tr('roomUnknown'),
    task: tr(`types.${task.task_type}`, { defaultValue: tr('types.other') }),
  });

  return <Card>
    <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
      <CardTitle className="text-lg">{tr('title')}</CardTitle>
      <Button type="button" variant="outline" size="sm" disabled={inbox.isFetching}
        onClick={() => inbox.refetch()}>{tr('refresh')}</Button>
    </CardHeader>
    <CardContent className="space-y-4">
      {inbox.isPending && <p className="text-sm text-muted-foreground" role="status">{tr('loading')}</p>}
      {inbox.isError && <p className="text-sm text-destructive" role="alert">{tr('loadError')}</p>}
      {feedback && <p className={feedback.error ? 'text-sm text-destructive' : 'text-sm'}
        role={feedback.error ? 'alert' : 'status'}>{tr(feedback.key)}</p>}
      {inbox.isSuccess && !mine.length && !incoming.length && !receipts.length &&
        <p className="text-sm text-muted-foreground">{tr('empty')}</p>}
      {incoming.length > 0 && <section className="space-y-2">
        <h3 className="font-medium">{tr('incoming')}</h3>
        <ul className="divide-y rounded-md border">
          {incoming.map(task => <li className="space-y-2 p-3 text-sm" key={task.id}>
            <p className="font-medium">{taskLabel(task)}</p>
            <p className="break-words text-muted-foreground">
              {tr('from', { name: task.handoff.from_name || tr('staffUnknown') })} · {task.handoff.reason}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={disabled} onClick={() => action.mutate({ task, command: 'accept' })}>{tr('accept')}</Button>
              <Button size="sm" variant="outline" disabled={disabled}
                onClick={() => action.mutate({ task, command: 'decline' })}>{tr('decline')}</Button>
            </div>
          </li>)}
        </ul>
      </section>}
      {mine.length > 0 && <section className="space-y-2">
        <h3 className="font-medium">{tr('mine')}</h3>
        <ul className="divide-y rounded-md border">
          {mine.map(task => <li className="space-y-2 p-3 text-sm" key={task.id}>
            <p className="font-medium">{taskLabel(task)}</p>
            {task.handoff ? <>
              <p className="break-words text-muted-foreground">{tr('waiting', { name: task.handoff.to_name })}</p>
              {task.handoff.offered_by === user.id && <Button size="sm" variant="outline" disabled={disabled}
                onClick={() => action.mutate({ task, command: 'withdraw' })}>{tr('withdraw')}</Button>}
            </> : <div className="flex flex-wrap gap-2">
              {task.status === 'in_progress'
                ? <Button size="sm" disabled={disabled} onClick={() => action.mutate({ task, command: 'complete' })}>{tr('complete')}</Button>
                : <Button size="sm" disabled={disabled} onClick={() => action.mutate({ task, command: 'start' })}>{tr('start')}</Button>}
              {recipients.length > 0 && <Button size="sm" variant="outline" disabled={disabled}
                onClick={() => setDraft({ id: task.id, target: '', reason: '' })}>{tr('transfer')}</Button>}
            </div>}
            {draft && activeDraft?.id === task.id && <form className="grid gap-2 sm:grid-cols-2" onSubmit={event => {
              event.preventDefault();
              if (!disabled && draft.target && draft.reason.trim().length >= 3) {
                action.mutate({ task, command: 'offer', target: draft.target, reason: draft.reason.trim() });
              }
            }}>
              <select aria-label={tr('recipient')} className="min-h-10 w-full rounded-md border bg-background px-2"
                value={draft.target} disabled={disabled} onChange={event => setDraft({ ...draft, target: event.target.value })}>
                <option value="">{tr('recipient')}</option>
                {recipients.map(person => <option key={person.id} value={person.id}>
                  {person.name || person.username}{person.name && person.username && ` · ${person.username}`}
                </option>)}
              </select>
              <Input aria-label={tr('reason')} placeholder={tr('reason')} maxLength={400} value={draft.reason}
                disabled={disabled} onChange={event => setDraft({ ...draft, reason: event.target.value })} />
              <div className="flex flex-wrap gap-2">
                <Button size="sm" type="submit" disabled={disabled || !draft.target || draft.reason.trim().length < 3}>{tr('send')}</Button>
                <Button size="sm" type="button" variant="ghost" disabled={disabled} onClick={() => setDraft(null)}>{tr('cancel')}</Button>
              </div>
            </form>}
          </li>)}
        </ul>
      </section>}
      {receipts.length > 0 && <section className="space-y-2">
        <h3 className="font-medium">{tr('receipts')}</h3>
        <ul className="divide-y rounded-md border">
          {receipts.map(task => <li className="p-3 text-sm" key={task.id}>
            {tr(`receipt.${task.last_handoff.status}`, {
              room: task.room_number || tr('roomUnknown'), name: task.last_handoff.to_name,
            })}
          </li>)}
        </ul>
      </section>}
    </CardContent>
  </Card>;
}
