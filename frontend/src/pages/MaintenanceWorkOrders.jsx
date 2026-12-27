import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { Camera, ReceiptText, CheckCircle, Play, Plus, RefreshCw, Wrench } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Label } from '@/components/ui/label';
import { PageHeader } from '@/components/ui/page-header';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import WorkOrderMediaDialog from './maintenance/WorkOrderMediaDialog';
import WorkOrderCostDialog from './maintenance/WorkOrderCostDialog';
import MaintenanceDialog from '@/components/pms/MaintenanceDialog';

const EMPTY_NEW_ORDER = { room_id: null, room_number: '', issue_type: 'other', priority: 'normal', description: '' };

const STATUS_STYLES = {
  open: 'bg-sky-100 text-sky-800',
  in_progress: 'bg-amber-100 text-amber-900',
  completed: 'bg-emerald-100 text-emerald-800',
  cancelled: 'bg-slate-100 text-slate-700',
};
const PRIORITY_STYLES = {
  urgent: 'bg-red-100 text-red-800',
  high: 'bg-amber-100 text-amber-800',
  normal: 'bg-slate-100 text-slate-700',
  low: 'bg-slate-100 text-slate-700',
};
const DEFAULT_FILTERS = { status: 'all', priority: 'all' };

export const availableMaintenanceTransitions = (status) => {
  if (status === 'open') return ['in_progress', 'completed'];
  if (status === 'in_progress') return ['completed'];
  return [];
};

function WorkOrderFilter({ name, label, values, value, onChange, t }) {
  const fieldId = `work-order-filter-${name}`;
  return (
    <div className="min-w-0 space-y-1.5">
      <Label htmlFor={fieldId}>{label}</Label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={fieldId}><SelectValue /></SelectTrigger>
        <SelectContent>
          <SelectItem value="all">{t('all')}</SelectItem>
          {Object.keys(values).map((key) => (
            <SelectItem key={key} value={key}>{t(`${name}.${key}`)}</SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

export default function MaintenanceWorkOrders() {
  const { t, i18n } = useTranslation(undefined, { keyPrefix: 'maintenance.workOrderPage' });
  const [items, setItems] = useState([]);
  const [filters, setFilters] = useState(DEFAULT_FILTERS);
  const [appliedFilters, setAppliedFilters] = useState(DEFAULT_FILTERS);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState(null);
  const [selectedWorkOrder, setSelectedWorkOrder] = useState(null);
  const [pending, setPending] = useState(null);
  const [costOrder, setCostOrder] = useState(null);
  const [newOrderOpen, setNewOrderOpen] = useState(false);
  const [newOrderForm, setNewOrderForm] = useState(EMPTY_NEW_ORDER);
  const [canManage, setCanManage] = useState(false);
  const [assignees, setAssignees] = useState([]);

  const loadData = useCallback(async (activeFilters, signal) => {
    setLoading(true);
    setListError(null);
    try {
      const params = Object.fromEntries(Object.entries(activeFilters).filter(([, value]) => value !== 'all'));
      const { data } = await axios.get('/maintenance/work-orders', { params, signal });
      if (!signal?.aborted) {
        setItems(data.items || []);
        setCanManage(data.can_manage === true);
      }
    } catch (error) {
      if (!signal?.aborted) setListError(error.response?.status === 403 ? 'view_denied' : 'load_error');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const request = new AbortController();
    loadData(appliedFilters, request.signal);
    return () => request.abort();
  }, [appliedFilters, loadData]);

  useEffect(() => {
    if (!canManage) return undefined;
    const request = new AbortController();
    axios.get('/maintenance/assignees', { signal: request.signal })
      .then(({ data }) => setAssignees(data.items || []))
      .catch(() => { if (!request.signal.aborted) setAssignees([]); });
    return () => request.abort();
  }, [canManage]);

  const assignOrder = async (order, userId) => {
    if (pending) return;
    setPending({ id: order.id, status: 'assign' });
    try {
      await axios.patch(`/maintenance/work-orders/${order.id}`, null, {
        params: { assigned_to_user_id: userId === 'none' ? '' : userId },
      });
      toast.success('Görevli kaydedildi');
      await loadData(appliedFilters);
    } catch (error) {
      toast.error(error.response?.status === 403 ? t('update_denied') : t('update_error'));
    } finally {
      setPending(null);
    }
  };

  const updateStatus = async (order, nextStatus) => {
    if (pending || !availableMaintenanceTransitions(order.status).includes(nextStatus)) return;
    setPending({ id: order.id, status: nextStatus });
    try {
      const { data } = await axios.patch(`/maintenance/work-orders/${order.id}`, null, {
        params: { status: nextStatus, expected_status: order.status },
      });
      if (data?.updated !== true) throw new Error('Work order was not changed');
      toast.success(t(nextStatus === 'completed' ? 'completed_message' : 'started_message'));
      if (data.room_released) toast.info('Oda bakımdan çıktı ve kat hizmetleri durumuna göre güncellendi.');
      await loadData(appliedFilters);
    } catch (error) {
      const status = error.response?.status;
      toast.error(t(status === 403 ? 'update_denied' : status === 409 ? 'changed_elsewhere' : 'update_error'));
      if (status === 409) await loadData(appliedFilters);
    } finally {
      setPending(null);
    }
  };

  const formatDate = (value) => {
    const date = new Date(value);
    return value && Number.isFinite(date.getTime())
      ? date.toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })
      : null;
  };

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={Wrench}
        title={t('title')}
        subtitle={t('subtitle')}
        className="mb-0"
        actions={(
          <div className="flex gap-2">
            <Button size="sm" onClick={() => { setNewOrderForm(EMPTY_NEW_ORDER); setNewOrderOpen(true); }} data-testid="maintenance-new-work-order">
              <Plus aria-hidden="true" />
              Yeni iş emri
            </Button>
            <Button variant="outline" size="sm" onClick={() => loadData(appliedFilters)} disabled={loading || !!pending}>
              <RefreshCw className={loading ? 'animate-spin' : ''} aria-hidden="true" />
              {t('refresh')}
            </Button>
          </div>
        )}
      />

      <Card>
        <CardContent className="p-4">
          <form
            className="grid items-end gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]"
            onSubmit={(event) => {
              event.preventDefault();
              setAppliedFilters({ ...filters });
            }}
          >
            <WorkOrderFilter name="status" label={t('status_label')} value={filters.status} values={STATUS_STYLES} t={t}
              onChange={(status) => setFilters({ ...filters, status })} />
            <WorkOrderFilter name="priority" label={t('priority_label')} value={filters.priority} values={PRIORITY_STYLES} t={t}
              onChange={(priority) => setFilters({ ...filters, priority })} />
            <Button type="submit" disabled={loading || !!pending}>{t('apply')}</Button>
          </form>
        </CardContent>
      </Card>

      <section aria-labelledby="work-order-list-heading" aria-busy={loading} className="space-y-3">
        <h2 id="work-order-list-heading" className="text-base font-semibold">
          {loading || listError ? t('title') : t('order_count', { count: items.length })}
        </h2>
        {loading && <p role="status" className="py-6 text-sm text-muted-foreground">{t('loading')}</p>}
        {listError && <p role="alert" className="rounded-md border border-destructive/30 p-4 text-sm text-destructive">{t(listError)}</p>}
        {!loading && !listError && items.length === 0 && <p className="py-6 text-sm text-muted-foreground">{t('empty')}</p>}
        {!loading && !listError && items.length > 0 && (
          <ul className="space-y-3">
            {items.map((order) => {
              const transitions = canManage ? availableMaintenanceTransitions(order.status) : [];
              const roomLabel = order.room_number ? t('room', { number: order.room_number }) : t('unassigned_room');
              const date = formatDate(order.created_at);
              return (
                <li key={order.id} data-testid={`work-order-${order.id}`}>
                  <Card>
                    <CardContent className="grid min-w-0 items-center gap-4 p-4 lg:grid-cols-[minmax(0,1fr)_auto]">
                      <div className="min-w-0 space-y-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="break-words font-semibold">
                            {t(`issue.${order.issue_type}`, { defaultValue: t('issue.other') })}
                          </h3>
                          <Badge variant="outline" className={STATUS_STYLES[order.status]}>
                            {t(`status.${order.status}`, { defaultValue: t('unknown') })}
                          </Badge>
                          <Badge variant="outline" className={PRIORITY_STYLES[order.priority]}>
                            {t(`priority.${order.priority}`, { defaultValue: t('unknown') })}
                          </Badge>
                        </div>
                        {order.description && <p className="whitespace-pre-wrap break-words text-sm">{order.description}</p>}
                        <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                          <div><dt className="sr-only">{t('location_label')}</dt><dd>{roomLabel}</dd></div>
                          {date && <div><dt className="sr-only">{t('date_label')}</dt><dd><time dateTime={order.created_at}>{date}</time></dd></div>}
                          {order.source && <div><dt className="inline">{t('source_label')}{' '}</dt>
                            <dd className="inline font-medium">{t(`source.${order.source}`, { defaultValue: t('unknown') })}</dd></div>}
                          {order.reported_by_role && <div><dt className="inline">{t('reported_by_label')}{' '}</dt>
                            <dd className="inline font-medium">{t(`role.${order.reported_by_role}`, { defaultValue: t('unknown') })}</dd></div>}
                          {order.assigned_to_name && <div><dt className="inline">Görevli:{' '}</dt>
                            <dd className="inline font-medium" data-testid={`work-order-assignee-${order.id}`}>{order.assigned_to_name}</dd></div>}
                        </dl>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        {transitions.map((next) => {
                          const Icon = next === 'in_progress' ? Play : CheckCircle;
                          const updating = pending?.id === order.id && pending.status === next;
                          return (
                            <Button key={next} variant="outline" className="min-h-10"
                              onClick={() => updateStatus(order, next)} disabled={!!pending}>
                              <Icon aria-hidden="true" />
                              {t(updating ? 'updating' : next === 'in_progress' ? 'start' : 'complete')}
                            </Button>
                          );
                        })}
                        {canManage && transitions.length > 0 && (
                          <Select value={order.assigned_to_user_id || 'none'} disabled={!!pending}
                            onValueChange={(value) => assignOrder(order, value)}>
                            <SelectTrigger className="min-h-10 w-44" aria-label="Görevli ata" data-testid={`work-order-assign-${order.id}`}>
                              <SelectValue placeholder="Görevli ata" />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="none">Görevli yok</SelectItem>
                              {assignees.map((user) => <SelectItem key={user.id} value={user.id}>{user.name}</SelectItem>)}
                            </SelectContent>
                          </Select>
                        )}
                        {canManage && (
                          <Button variant="outline" className="min-h-10" onClick={() => setCostOrder(order)}>
                            <ReceiptText aria-hidden="true" />{t('costs')}
                          </Button>
                        )}
                        {canManage && (
                          <Button variant="secondary" className="min-h-10" onClick={() => setSelectedWorkOrder(order)}>
                            <Camera aria-hidden="true" />{t('media')}
                          </Button>
                        )}
                      </div>
                    </CardContent>
                  </Card>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {costOrder && (
        <WorkOrderCostDialog key={costOrder.id} order={costOrder} onClose={() => setCostOrder(null)}
          onSaved={() => loadData(appliedFilters)} />
      )}
      {selectedWorkOrder && (
        <WorkOrderMediaDialog
          key={selectedWorkOrder.id}
          order={selectedWorkOrder}
          onClose={() => setSelectedWorkOrder(null)}
          t={t}
          formatDate={formatDate}
        />
      )}
      <MaintenanceDialog
        open={newOrderOpen}
        onClose={() => setNewOrderOpen(false)}
        maintenanceForm={newOrderForm}
        setMaintenanceForm={setNewOrderForm}
        source="maintenance"
        onSuccess={() => loadData(appliedFilters)}
      />
    </div>
  );
}
