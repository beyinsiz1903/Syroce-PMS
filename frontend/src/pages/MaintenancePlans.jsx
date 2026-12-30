import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Clock, ListChecks, Plus, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { PageHeader } from '@/components/ui/page-header';
import { hasEffectivePermission, roleValue } from '@/utils/moduleAccess';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';

const FREQUENCIES = ['days', 'weeks', 'months'];
const ISSUES = ['plumbing', 'hvac', 'electrical', 'furniture', 'housekeeping_damage', 'other'];
const PRIORITIES = ['low', 'normal', 'high', 'urgent'];
const EMPTY_FORM = {
  asset_id: '',
  frequency_type: 'months',
  frequency_value: '3',
  next_due_date: '',
  description: '',
  default_issue_type: 'other',
  default_priority: 'normal',
};

function PlanSelect({ field, label, form, setField, disabled, placeholder, children }) {
  const id = `maintenance-plan-${field}`;
  return (
    <div className="min-w-0 space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select value={form[field]} onValueChange={(value) => setField(field, value)} disabled={disabled}>
        <SelectTrigger id={id}><SelectValue placeholder={placeholder} /></SelectTrigger>
        <SelectContent>{children}</SelectContent>
      </Select>
    </div>
  );
}

export default function MaintenancePlans({ user }) {
  // Adding records and creating due work orders stay with the administrator; the maintenance team reads.
  const canAdd = !user || roleValue(user) === 'admin' || hasEffectivePermission(user, 'system_settings');
  const { t, i18n } = useTranslation(undefined, { keyPrefix: 'maintenance.planPage' });
  const [items, setItems] = useState([]);
  const [assets, setAssets] = useState([]);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  const [action, setAction] = useState(null);
  const [saveError, setSaveError] = useState(null);
  const [scheduleResult, setScheduleResult] = useState(null);
  const actionInFlight = useRef(false);

  useEffect(() => {
    const request = new AbortController();
    setLoading(true);
    setLoadError(null);
    const options = { signal: request.signal };
    Promise.all([axios.get('/maintenance/plans', options), axios.get('/maintenance/assets', options)])
      .then(([plans, equipment]) => {
        if (request.signal.aborted) return;
        setItems(plans.data.items || []);
        setAssets(equipment.data.items || []);
      })
      .catch((error) => {
        if (!request.signal.aborted) setLoadError(displayErrorMessage(error.response?.status === 403 ? 'view_denied' : 'load_error'));
      })
      .finally(() => {
        if (!request.signal.aborted) setLoading(false);
      });
    return () => request.abort();
  }, [revision]);

  const setField = (field, value) => setForm((current) => ({ ...current, [field]: value }));
  const frequencyValue = Number(form.frequency_value);
  const dueDate = new Date(form.next_due_date);
  const formValid = form.asset_id && Number.isInteger(frequencyValue) && frequencyValue >= 1 && Number.isFinite(dueDate.getTime());
  const savePlan = async (event) => {
    event.preventDefault();
    if (!formValid || actionInFlight.current) return;
    actionInFlight.current = true;
    setAction('save');
    setSaveError(null);
    try {
      const { data } = await axios.post('/maintenance/plans', {
        ...form,
        frequency_value: frequencyValue,
        next_due_date: dueDate.toISOString(),
        description: form.description.trim(),
      });
      if (!data?.id) throw new Error('Plan creation did not return an ID');
      setDialogOpen(false);
      setRevision((value) => value + 1);
      toast.success(t('saved'));
    } catch (error) {
      setSaveError(error.response?.status === 403 ? 'edit_denied' : 'save_error');
    } finally {
      actionInFlight.current = false;
      setAction(null);
    }
  };

  const runScheduler = async () => {
    if (loading || actionInFlight.current) return;
    actionInFlight.current = true;
    setAction('run');
    setScheduleResult(null);
    try {
      const { data } = await axios.post('/maintenance/plans/run-scheduler');
      setScheduleResult({ created: data.created_count ?? 0, skipped: data.skipped_count ?? 0 });
      setRevision((value) => value + 1);
    } catch (error) {
      toast.error(displayErrorMessage(t(error.response?.status === 403 ? 'run_denied' : 'run_error')));
    } finally {
      actionInFlight.current = false;
      setAction(null);
    }
  };

  const assetById = new Map(assets.map((asset) => [asset.id, asset]));
  const formatDate = (value) => {
    const date = new Date(value);
    return value && Number.isFinite(date.getTime())
      ? date.toLocaleDateString(i18n?.language, { dateStyle: 'medium', timeZone: 'UTC' })
      : '—';
  };

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={ListChecks}
        title={t('title')}
        subtitle={t('subtitle')}
        className="mb-0"
        actions={(
          <>
            <Button size="sm" variant="outline" onClick={() => setRevision((value) => value + 1)} disabled={loading || !!action}>
              <RefreshCw aria-hidden="true" />{t('refresh')}
            </Button>
            {canAdd && <Button size="sm" variant="outline" onClick={runScheduler} disabled={loading || !!loadError || !!action}>
              <Clock aria-hidden="true" />{t(action === 'run' ? 'running' : 'run')}
            </Button>}
            {canAdd && <Button size="sm" disabled={loading || !!loadError || !!action} onClick={() => {
              setForm(EMPTY_FORM);
              setSaveError(null);
              setDialogOpen(true);
            }}>
              <Plus aria-hidden="true" />{t('new')}
            </Button>}
          </>
        )}
      />

      {scheduleResult && (
        <div role="status" className="rounded-lg border bg-card p-4 text-sm">
          <p className="font-medium">{t(scheduleResult.created > 0 ? 'orders_created' : 'no_due', { count: scheduleResult.created })}</p>
          {scheduleResult.skipped > 0 && <p className="mt-1 text-muted-foreground">{t('plans_skipped', { count: scheduleResult.skipped })}</p>}
        </div>
      )}

      <section aria-labelledby="maintenance-plan-heading" aria-busy={loading} className="space-y-3">
        <h2 id="maintenance-plan-heading" className="text-base font-semibold">
          {loading || loadError ? t('list_title') : t('count', { count: items.length })}
        </h2>
        {loading && <p role="status" className="py-6 text-sm text-muted-foreground">{t('loading')}</p>}
        {loadError && <p role="alert" className="rounded-md border border-destructive/30 p-4 text-sm text-destructive">{t(loadError)}</p>}
        {!loading && !loadError && items.length === 0 && <p className="py-6 text-sm text-muted-foreground">{t('empty')}</p>}
        {!loading && !loadError && items.length > 0 && (
          <ul className="space-y-3">
            {items.map((plan) => {
              const asset = assetById.get(plan.asset_id);
              return (
                <li key={plan.id} data-testid={`maintenance-plan-${plan.id}`}>
                  <Card>
                    <CardContent className="grid min-w-0 gap-4 p-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
                      <div className="min-w-0 space-y-1.5">
                        <h3 className="break-words font-semibold">{asset?.name || t(plan.asset_id ? 'asset_unavailable' : 'no_asset')}</h3>
                        {asset?.room_number && <p className="break-words text-xs text-muted-foreground">{t('room', { number: asset.room_number })}</p>}
                        {plan.description && <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{plan.description}</p>}
                        {plan.is_active === false && <Badge variant="outline">{t('inactive')}</Badge>}
                      </div>
                      <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
                        <div>
                          <dt className="text-xs text-muted-foreground">{t('interval')}</dt>
                          <dd className="font-medium">{t(`intervals.${plan.frequency_type}`, { count: plan.frequency_value, defaultValue: '—' })}</dd>
                        </div>
                        <div>
                          <dt className="text-xs text-muted-foreground">{t('due')}</dt>
                          <dd className="font-medium">{formatDate(plan.next_due_date)}</dd>
                        </div>
                        <div>
                          <dt className="text-xs text-muted-foreground">{t('issue')}</dt>
                          <dd className="font-medium">{t(`issues.${plan.default_issue_type}`, { defaultValue: t('issues.other') })}</dd>
                        </div>
                        <div>
                          <dt className="text-xs text-muted-foreground">{t('priority')}</dt>
                          <dd className="font-medium">{t(`priorities.${plan.default_priority}`, { defaultValue: '—' })}</dd>
                        </div>
                      </dl>
                    </CardContent>
                  </Card>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <Dialog open={dialogOpen} onOpenChange={(open) => { if (action !== 'save') setDialogOpen(open); }}>
        <DialogContent className="max-h-[90dvh] w-[95vw] max-w-lg overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{t('dialog_title')}</DialogTitle>
            <DialogDescription>{t(assets.length ? 'dialog_description' : 'no_assets')}</DialogDescription>
          </DialogHeader>
          <form onSubmit={savePlan} className="space-y-4">
            <PlanSelect field="asset_id" label={t('asset')} form={form} setField={setField} disabled={action === 'save' || !assets.length} placeholder={t('select_asset')}>
              {assets.map((asset) => (
                <SelectItem key={asset.id} value={asset.id}>
                  {asset.name}{asset.room_number ? ` · ${t('room', { number: asset.room_number })}` : ''}
                </SelectItem>
              ))}
            </PlanSelect>
            <div className="grid gap-3 sm:grid-cols-2">
              <PlanSelect field="frequency_type" label={t('frequency_type')} form={form} setField={setField} disabled={action === 'save'}>
                {FREQUENCIES.map((value) => <SelectItem key={value} value={value}>{t(`frequencies.${value}`)}</SelectItem>)}
              </PlanSelect>
              <div className="space-y-1.5">
                <Label htmlFor="plan-frequency-value">{t('frequency_value')}</Label>
                <Input id="plan-frequency-value" type="number" min="1" step="1" required value={form.frequency_value}
                  disabled={action === 'save'} onChange={(event) => setField('frequency_value', event.target.value)} />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="plan-due-date">{t('due')}</Label>
              <Input id="plan-due-date" type="date" required value={form.next_due_date} disabled={action === 'save'}
                onChange={(event) => setField('next_due_date', event.target.value)} />
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <PlanSelect field="default_issue_type" label={t('issue')} form={form} setField={setField} disabled={action === 'save'}>
                {ISSUES.map((value) => <SelectItem key={value} value={value}>{t(`issues.${value}`)}</SelectItem>)}
              </PlanSelect>
              <PlanSelect field="default_priority" label={t('priority')} form={form} setField={setField} disabled={action === 'save'}>
                {PRIORITIES.map((value) => <SelectItem key={value} value={value}>{t(`priorities.${value}`)}</SelectItem>)}
              </PlanSelect>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="plan-description">{t('description')}</Label>
              <Textarea id="plan-description" value={form.description} disabled={action === 'save'}
                onChange={(event) => setField('description', event.target.value)} />
            </div>
            {saveError && <p role="alert" className="text-sm text-destructive">{t(saveError)}</p>}
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="outline" disabled={action === 'save'} onClick={() => setDialogOpen(false)}>{t('cancel')}</Button>
              <Button type="submit" disabled={!formValid || !!action}>{t(action === 'save' ? 'saving' : 'save')}</Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
