import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import apiErrorText from '@/utils/apiErrorText';

const endpoint = '/housekeeping/work-plan/rules';

export default function HousekeepingWorkloadSettings({ onSaved }) {
  const { t } = useTranslation();
  const tr = (key, options) => t(`hkWorkPlan.rules.${key}`, options);
  const [expanded, setExpanded] = useState(false);
  const [config, setConfig] = useState(null);
  const [roomType, setRoomType] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [conflict, setConflict] = useState(false);

  const run = async callback => {
    setPending(true);
    setError('');
    setMessage('');
    setConflict(false);
    try {
      await callback();
    } catch (failure) {
      const stale = failure.response?.status === 409;
      setConflict(stale);
      setError(stale ? tr('stale') : apiErrorText(failure, tr('failed')));
    } finally {
      setPending(false);
    }
  };

  const load = async () => {
    const { data } = await axios.get(endpoint);
    setConfig(data);
    setRoomType(previous => data.available_room_types.includes(previous) ? previous : data.available_room_types[0] || '');
  };

  const save = async event => {
    event.preventDefault();
    await run(async () => {
      const { data } = await axios.put(endpoint, {
        revision: config.revision,
        defaults: config.defaults,
        room_types: config.room_types,
      });
      setConfig(previous => ({ ...previous, ...data }));
      setMessage(tr('saved'));
      onSaved();
    });
  };

  const taskTypes = Object.keys(config?.defaults || {});
  const selected = config?.room_types.find(rule => rule.room_type === roomType);
  const changeRoomMinutes = (task, value) => {
    setConfig(previous => {
      const current = previous.room_types.find(rule => rule.room_type === roomType);
      const minutes = { ...current?.minutes };
      if (value === '') delete minutes[task];
      else minutes[task] = Number(value);
      const rules = previous.room_types.filter(rule => rule.room_type !== roomType);
      if (Object.keys(minutes).length) rules.push({ room_type: roomType, minutes });
      return { ...previous, room_types: rules };
    });
  };

  return (
    <div className="rounded-md border p-3">
      <Button type="button" variant="ghost" aria-expanded={expanded} onClick={() => {
        setExpanded(!expanded);
        if (!expanded && !config && !pending) run(load);
      }}>{tr('title')}</Button>
      {expanded && <div className="space-y-3 pt-2">
        {pending && !config && <p role="status" className="text-sm text-muted-foreground">{tr('loading')}</p>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {(!config && error || conflict) && <Button type="button" variant="outline" onClick={() => run(load)}
          disabled={pending}>{tr('reload')}</Button>}
        {message && <p role="status" className="text-sm">{message}</p>}
        {config && <form onSubmit={save} className="space-y-4">
          <fieldset disabled={pending} className="space-y-2">
            <legend className="text-sm font-medium">{tr('defaults')}</legend>
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {taskTypes.map(task => <label key={task} className="space-y-1 text-sm">
                <span>{tr(`task.${task}`)}</span>
                <Input type="number" min={5} max={180} required value={config.defaults[task]}
                  onChange={event => {
                    const value = event.target.value;
                    setConfig(previous => ({ ...previous, defaults: { ...previous.defaults, [task]: value === '' ? '' : Number(value) } }));
                  }} />
              </label>)}
            </div>
          </fieldset>
          {config.available_room_types.length > 0 && <fieldset disabled={pending} className="space-y-2">
            <legend className="text-sm font-medium">{tr('byRoomType')}</legend>
            <label className="grid max-w-sm gap-1 text-sm">
              {tr('roomType')}
              <select className="min-h-10 rounded-md border bg-background px-3" value={roomType}
                onChange={event => setRoomType(event.target.value)}>
                {config.available_room_types.map(option => <option key={option} value={option}>{option}</option>)}
              </select>
            </label>
            <p className="text-sm text-muted-foreground">{tr('roomHelp')}</p>
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {taskTypes.map(task => <label key={task} className="space-y-1 text-sm">
                <span>{tr(`task.${task}`)}</span>
                <Input type="number" min={5} max={180} placeholder={String(config.defaults[task])}
                  aria-label={tr('roomMinutes', { task: tr(`task.${task}`), room: roomType })}
                  value={selected?.minutes[task] ?? ''} onChange={event => changeRoomMinutes(task, event.target.value)} />
              </label>)}
            </div>
          </fieldset>}
          <Button type="submit" disabled={pending || conflict}>{tr('save')}</Button>
        </form>}
      </div>}
    </div>
  );
}
