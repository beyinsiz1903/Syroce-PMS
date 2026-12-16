import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import apiErrorText from '@/utils/apiErrorText';
import HousekeepingWorkloadSettings from '@/components/HousekeepingWorkloadSettings';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';

export default function HousekeepingWorkPlan() {
  const { t } = useTranslation();
  const tr = (key, opts) => t(`hkWorkPlan.${key}`, opts);
  const [day, setDay] = useState('');
  const [capacity, setCapacity] = useState({});
  const [plan, setPlan] = useState(null);
  const [dirty, setDirty] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [taskId, setTaskId] = useState('');
  const [target, setTarget] = useState('');
  const [reason, setReason] = useState('');
  const selected = plan?.assigned_tasks.find(row => row.id === taskId);
  const payload = { business_date: day || null, staff_minutes: capacity };
  const run = async callback => {
    setPending(true);
    setError('');
    setMessage('');
    try { await callback(); }
    catch (failure) { setError(apiErrorText(failure, tr('failed'))); }
    finally { setPending(false); }
  };
  const preview = async () => {
    const { data } = await axios.post('/housekeeping/work-plan/preview', payload);
    setPlan(data);
    setDay(data.business_date);
    setDirty(false);
  };
  const appliedCount = plan?.items.filter(item => item.staff_id && !item.forecast).length || 0;
  return (
    <Card>
      <CardHeader><CardTitle>{tr('title')}</CardTitle></CardHeader>
      <CardContent className="space-y-4">
        <p className="text-sm text-muted-foreground">{tr('description')}</p>
        <HousekeepingWorkloadSettings onSaved={() => setDirty(true)} />
        <form className="flex flex-wrap items-end gap-3" onSubmit={e => { e.preventDefault(); run(preview); }}>
          <label className="text-sm">
            {tr('date')}
            <Input type="date" value={day} disabled={pending} onChange={e => { setDay(e.target.value); setDirty(true); }} />
          </label>
          <Button variant="outline" disabled={pending} type="submit">{tr('preview')}</Button>
        </form>
        {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
        {message && <p className="text-sm" role="status">{message}</p>}
        {plan && <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {plan.staff.map(person => <label key={person.id} className="space-y-1 rounded-md border p-3 text-sm">
              <span className="block font-medium">{person.name}</span>
              <span className="block">{tr('minutes', { used: person.work_minutes, free: person.remaining_minutes })}</span>
              {person.handoff_minutes > 0 && <span className="block">{tr('handoffCapacity', { minutes: person.handoff_minutes })}</span>}
              {person.overbooked_minutes > 0 && <span className="block text-destructive">
                {tr('overbooked', { minutes: person.overbooked_minutes })}
              </span>}
              <Input aria-label={tr('capacity', { name: person.name })} type="number" min="0" max="960"
                value={capacity[person.id] ?? person.available_minutes} disabled={pending}
                onChange={e => { setCapacity(prev => ({ ...prev, [person.id]: Number(e.target.value) })); setDirty(true); }} />
            </label>)}
          </div>
          {!plan.staff.length && <p role="status">{tr('noStaff')}</p>}
          <p className="text-sm font-medium">{tr('uncovered', { count: plan.uncovered_minutes })}</p>
          {plan.uncovered_minutes > 0 && <p className="text-sm text-muted-foreground">
            {tr('uncoveredBreakdown', { ready: plan.uncovered_ready_minutes, forecast: plan.uncovered_forecast_minutes })}
          </p>}
          {plan.items.length > 0 && <ul className="divide-y rounded-md border">
            {plan.items.map(row => <li key={`${row.forecast}-${row.id}`} className="flex flex-wrap justify-between gap-x-3 p-2 text-sm">
              <span>{tr('room', { number: row.room_number, minutes: row.minutes })}
                {row.same_day_arrival && <span className="ml-2 rounded border px-1.5 py-0.5 text-xs font-medium">{tr('sameDayArrival')}</span>}
              </span>
              <span>{row.staff_name || tr('unassigned')}{row.forecast && ` · ${tr('forecast')}`}</span>
            </li>)}
          </ul>}
          <Button disabled={pending || dirty || !plan.can_apply || !appliedCount} onClick={() => run(async () => {
            const { data } = await axios.post('/housekeeping/work-plan/apply', { ...payload, plan_token: plan.plan_token });
            setDirty(true);
            await preview();
            setMessage(tr('applied', { count: data.assigned }));
          })}>{tr('apply')}</Button>
          {plan.can_apply && plan.assigned_tasks.length > 0 && <form className="space-y-2 border-t pt-4"
            onSubmit={e => { e.preventDefault(); run(async () => {
              await axios.post(`/housekeeping/tasks/${taskId}/handoff`, { target_user_id: target, reason });
              await preview();
              setTaskId(''); setTarget(''); setReason('');
              setMessage(tr('offered'));
            }); }}>
            <h3 className="font-medium">{tr('handoff')}</h3>
            <div className="grid gap-2 sm:grid-cols-3">
              <select aria-label={tr('task')} className="min-h-10 rounded-md border bg-background p-2" value={taskId}
                disabled={pending} onChange={e => { setTaskId(e.target.value); setTarget(''); }}>
                <option value="">{tr('task')}</option>
                {plan.assigned_tasks.map(row => <option key={row.id} value={row.id} disabled={!!row.handoff}>
                  {row.room_number} · {row.name}{row.handoff && ` · ${tr('offered')}`}
                </option>)}
              </select>
              <select aria-label={tr('recipient')} className="min-h-10 rounded-md border bg-background p-2" value={target}
                disabled={pending || !selected} onChange={e => setTarget(e.target.value)}>
                <option value="">{tr('recipient')}</option>
                {plan.staff.filter(row => row.id !== selected?.staff_id).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
              </select>
              <Input aria-label={tr('reason')} placeholder={tr('reason')} value={reason} maxLength={400} disabled={pending}
                onChange={e => setReason(e.target.value)} />
            </div>
            <Button type="submit" variant="outline" disabled={pending || !selected || !target || reason.trim().length < 3}>{tr('offer')}</Button>
          </form>}
        </>}
      </CardContent>
    </Card>
  );
}
