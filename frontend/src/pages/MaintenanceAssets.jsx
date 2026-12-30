import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Database, Plus, RefreshCw } from 'lucide-react';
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

const ASSET_TYPES = ['hvac', 'plumbing', 'electrical', 'elevator', 'room_fixture', 'other'];
const ASSET_DETAILS = ['room_number', 'location', 'manufacturer', 'model', 'serial_number'];
const EMPTY_FORM = {
  name: '',
  asset_type: 'hvac',
  room_number: '',
  location: '',
  manufacturer: '',
  model: '',
  serial_number: '',
};

function AssetTypeSelect({ id, value, onChange, includeAll = false, disabled, t }) {
  return (
    <div className="min-w-0 space-y-1.5">
      <Label htmlFor={id}>{t('type')}</Label>
      <Select value={value} onValueChange={onChange} disabled={disabled}>
        <SelectTrigger id={id}><SelectValue /></SelectTrigger>
        <SelectContent>
          {includeAll && <SelectItem value="all">{t('all_types')}</SelectItem>}
          {ASSET_TYPES.map((type) => <SelectItem key={type} value={type}>{t(`types.${type}`)}</SelectItem>)}
        </SelectContent>
      </Select>
    </div>
  );
}

export default function MaintenanceAssets({ user }) {
  // Adding records stays with the administrator; the maintenance team reads.
  const canAdd = !user || roleValue(user) === 'admin' || hasEffectivePermission(user, 'system_settings');
  const { t } = useTranslation(undefined, { keyPrefix: 'maintenance.assetPage' });
  const [items, setItems] = useState([]);
  const [assetType, setAssetType] = useState('all');
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(null);
  const saveInFlight = useRef(false);

  useEffect(() => {
    const request = new AbortController();
    const params = assetType === 'all' ? {} : { asset_type: assetType };
    setLoading(true);
    setListError(null);
    axios.get('/maintenance/assets', { params, signal: request.signal }).then(({ data }) => {
      if (!request.signal.aborted) setItems(data.items || []);
    }).catch((error) => {
      if (!request.signal.aborted) setListError(error.response?.status === 403 ? 'view_denied' : 'load_error');
    }).finally(() => {
      if (!request.signal.aborted) setLoading(false);
    });
    return () => request.abort();
  }, [assetType, revision]);

  const openCreate = () => {
    setForm({ ...EMPTY_FORM, asset_type: assetType === 'all' ? EMPTY_FORM.asset_type : assetType });
    setSaveError(null);
    setDialogOpen(true);
  };

  const handleCreate = async (event) => {
    event.preventDefault();
    if (saveInFlight.current) return;
    const payload = Object.fromEntries(Object.entries(form).map(([key, value]) => [key, value.trim()]));
    if (!payload.name) {
      setSaveError('name_required');
      return;
    }
    saveInFlight.current = true;
    setSaving(true);
    setSaveError(null);
    try {
      const { data } = await axios.post('/maintenance/assets', payload);
      if (!data?.id) throw new Error('Asset creation did not return an ID');
      if (assetType !== 'all' && assetType !== payload.asset_type) setAssetType(payload.asset_type);
      setRevision((value) => value + 1);
      setDialogOpen(false);
      toast.success(t('created'));
    } catch (error) {
      setSaveError(error.response?.status === 403 ? 'edit_denied' : 'create_error');
    } finally {
      saveInFlight.current = false;
      setSaving(false);
    }
  };

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={Database}
        title={t('title')}
        subtitle={t('subtitle')}
        className="mb-0"
        actions={(
          <>
            <Button variant="outline" size="sm" onClick={() => setRevision((value) => value + 1)} disabled={loading}>
              <RefreshCw aria-hidden="true" className={loading ? 'animate-spin' : ''} />{t('refresh')}
            </Button>
            {canAdd && <Button size="sm" onClick={openCreate} disabled={listError === 'view_denied'}>
              <Plus aria-hidden="true" />{t('new_asset')}
            </Button>}
          </>
        )}
      />

      <Card>
        <CardContent className="p-4">
          <div className="max-w-sm">
            <AssetTypeSelect id="asset-type-filter" value={assetType} onChange={setAssetType} includeAll t={t} />
          </div>
        </CardContent>
      </Card>

      <section aria-labelledby="asset-list-heading" aria-busy={loading} className="space-y-3">
        <h2 id="asset-list-heading" className="text-base font-semibold">
          {loading || listError ? t('list_title') : t('count', { count: items.length })}
        </h2>
        {loading && <p role="status" className="py-6 text-sm text-muted-foreground">{t('loading')}</p>}
        {listError && <p role="alert" className="rounded-md border border-destructive/30 p-4 text-sm text-destructive">{t(listError)}</p>}
        {!loading && !listError && items.length === 0 && <p className="py-6 text-sm text-muted-foreground">{t(assetType === 'all' ? 'empty' : 'empty_filter')}</p>}
        {!loading && !listError && items.length > 0 && (
          <ul className="space-y-3">
            {items.map((asset) => (
              <li key={asset.id} data-testid={`asset-${asset.id}`}>
                <Card>
                  <CardContent className="grid min-w-0 gap-4 p-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,3fr)]">
                    <div className="min-w-0 space-y-1.5">
                      <h3 className="break-words font-semibold">{asset.name}</h3>
                      <Badge variant="secondary" className="max-w-full whitespace-normal">
                        {t(`types.${asset.asset_type}`, { defaultValue: t('unknown_type') })}
                      </Badge>
                    </div>
                    <dl className="grid min-w-0 grid-cols-2 content-start gap-x-3 gap-y-2 text-sm sm:grid-cols-3 lg:grid-cols-5">
                      {ASSET_DETAILS.map((field) => (
                        <div key={field} className="min-w-0">
                          <dt className="text-xs text-muted-foreground">{t(`fields.${field}`)}</dt>
                          <dd className="break-words font-medium">{asset[field] || '—'}</dd>
                        </div>
                      ))}
                    </dl>
                  </CardContent>
                </Card>
              </li>
            ))}
          </ul>
        )}
      </section>

      <Dialog open={dialogOpen} onOpenChange={(open) => { if (!saving) setDialogOpen(open); }}>
        <DialogContent className="max-h-[90dvh] w-[95vw] max-w-lg overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{t('dialog_title')}</DialogTitle>
            <DialogDescription>{t('dialog_description')}</DialogDescription>
          </DialogHeader>
          <form onSubmit={handleCreate} className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="asset-name">{t('fields.name')}</Label>
              <Input id="asset-name" required value={form.name} disabled={saving} placeholder={t('name_example')}
                onChange={(event) => setForm({ ...form, name: event.target.value })} />
            </div>
            <AssetTypeSelect id="new-asset-type" value={form.asset_type} disabled={saving} t={t}
              onChange={(asset_type) => setForm({ ...form, asset_type })} />
            <div className="grid gap-3 sm:grid-cols-2">
              {ASSET_DETAILS.map((field) => (
                <div key={field} className="min-w-0 space-y-1.5">
                  <Label htmlFor={`asset-${field}`}>{t(`fields.${field}`)}</Label>
                  <Input id={`asset-${field}`} value={form[field]} disabled={saving}
                    onChange={(event) => setForm({ ...form, [field]: event.target.value })} />
                </div>
              ))}
            </div>
            {saveError && <p role="alert" className="text-sm text-destructive">{t(saveError)}</p>}
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="outline" onClick={() => setDialogOpen(false)} disabled={saving}>{t('cancel')}</Button>
              <Button type="submit" disabled={saving || !form.name.trim()}>{t(saving ? 'saving' : 'save')}</Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
