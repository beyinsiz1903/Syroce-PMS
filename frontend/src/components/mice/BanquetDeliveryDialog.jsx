import { useEffect, useState } from 'react';
import axios from 'axios';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import apiErrorText from '@/utils/apiErrorText';

const fieldNames = { name: 'Ad', start_date: 'Başlangıç', end_date: 'Bitiş', pax: 'Kuver',
  resources: 'Kaynak', quantity: 'Adet', unit: 'Birim', spaces: 'Salon', space_name: 'Salon adı',
  starts_at: 'Başlangıç', ends_at: 'Bitiş', setup_style: 'Düzen', expected_pax: 'Salon kişi sayısı',
  setup_minutes: 'Kurulum süresi', teardown_minutes: 'Söküm süresi', agenda: 'Program' };
const label = field => field.replace(/[a-z_]+/g, key => fieldNames[key] || key);
const valueText = value => value == null ? '—' : typeof value === 'object'
  ? Object.values(value).filter(v => v != null).join(' · ') : String(value);

export default function BanquetDeliveryDialog({ notificationId, onClose, onOpenKitchen }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let current = true;
    setData(null);
    setError('');
    axios.get('/mice/document-deliveries/' + encodeURIComponent(notificationId))
      .then(response => { if (current) setData(response.data); })
      .catch(e => { if (current) setError(apiErrorText(e, 'Banket emri yüklenemedi')); });
    return () => { current = false; };
  }, [notificationId, refresh]);

  async function acknowledge() {
    setSaving(true);
    setError('');
    try {
      await axios.post(`/mice/events/${data.event_id}/documents/${data.document_id}/acknowledge`);
      setData(null);
      setRefresh(n => n + 1);
    } catch (e) {
      setError(apiErrorText(e, 'Teslim alındısı kaydedilemedi'));
    } finally { setSaving(false); }
  }

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
    <DialogContent className="max-h-[80vh] overflow-auto">
      <DialogHeader><DialogTitle>Banket emri{data && ` v${data.number} · ${data.order.name}`}</DialogTitle></DialogHeader>
      {error && <div role="alert">{error} <Button variant="outline" onClick={() => setRefresh(n => n + 1)}>Yenile</Button></div>}
      {!data && !error && <p role="status">Emir yükleniyor…</p>}
      {data && <>
        <p>{data.order.start_date} – {data.order.end_date} · {data.order.pax} kuver</p>
        <p>{data.reason}</p>
        <ul>{data.order.resources.map((row, i) => <li key={i}>{row.name} · {row.quantity} {row.unit}{row.space_name ? ` · ${row.space_name}` : ''}</li>)}</ul>
        <ul>{data.order.spaces.map((row, i) => <li key={i}>{row.space_name} · {row.starts_at} – {row.ends_at} · {row.setup_style}</li>)}</ul>
        {!!data.changes.length && <section><h3>Önceki sürüme göre değişiklikler</h3><ul>{data.changes.map(change =>
          <li key={change.field}>{label(change.field)} · {valueText(change.before)} → {valueText(change.after)}</li>)}</ul></section>}
        {data.acknowledged_at && <p role="status">Teslim alındı · {new Date(data.acknowledged_at).toLocaleString('tr-TR')}</p>}
        {!data.current && <p>Bu emrin daha yeni bir sürümü var.</p>}
        <div className="flex flex-wrap gap-2">
          {data.current && !data.acknowledged_at && <Button disabled={saving} onClick={acknowledge}>Belgeyi inceledim / teslim aldım</Button>}
          {data.department === 'kitchen' && onOpenKitchen && <Button variant="outline" onClick={onOpenKitchen}>
            {t('miceRelease.openKitchen', 'Open kitchen board')}
          </Button>}
        </div>
      </>}
    </DialogContent>
  </Dialog>;
}
