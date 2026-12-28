import { useEffect, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';

const TARGETS = [
  { id: 'logo', label: 'Logo' },
  { id: 'netsis', label: 'Netsis' },
  { id: 'other', label: 'Diğer program' },
];

function parseMap(text) {
  const map = {};
  for (const line of String(text || '').split('\n')) {
    const [src, dst] = line.split(/[;=\t]/).map(part => (part || '').trim());
    if (src && dst) map[src] = dst;
  }
  return map;
}

function mapToText(map) {
  return Object.entries(map || {}).map(([src, dst]) => `${src}=${dst}`).join('\n');
}

async function download(batchId, format, name) {
  const res = await axios.get(`/gl/erp-export/batches/${batchId}/file`, { params: { format }, responseType: 'blob' });
  const url = URL.createObjectURL(res.data);
  const link = document.createElement('a');
  link.href = url;
  link.download = `${name}.${format}`;
  link.click();
  URL.revokeObjectURL(url);
}

/** Posted journal entries handed to the accounting program once, as a spreadsheet. */
export default function ErpJournalExportCard({ defaultStart = '', defaultEnd = '' }) {
  const [target, setTarget] = useState('logo');
  const [start, setStart] = useState(defaultStart);
  const [end, setEnd] = useState(defaultEnd);
  const [mapText, setMapText] = useState('');
  const [preview, setPreview] = useState(null);
  const [batches, setBatches] = useState([]);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try {
      const [mapping, list] = await Promise.all([
        axios.get('/gl/erp-export/mapping', { params: { target } }),
        axios.get('/gl/erp-export/batches', { params: { target } }),
      ]);
      setMapText(mapToText(mapping.data?.account_map));
      setBatches(list.data?.batches || []);
    } catch {
      setBatches([]);
    }
  };

  useEffect(() => { setPreview(null); load(); }, [target]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (fn) => {
    setBusy(true);
    try { await fn(); } catch (err) { toast.error(err.response?.data?.detail || 'İşlem tamamlanamadı'); } finally { setBusy(false); }
  };

  const saveMap = () => run(async () => {
    await axios.put('/gl/erp-export/mapping', { target, account_map: parseMap(mapText) });
    toast.success('Hesap eşlemesi kaydedildi');
  });

  const doPreview = () => run(async () => {
    const res = await axios.get('/gl/erp-export/preview', { params: { target, start, end } });
    setPreview(res.data || null);
  });

  const createBatch = () => run(async () => {
    const res = await axios.post('/gl/erp-export/batches', { target, start, end });
    toast.success(`${res.data?.entry_ids?.length || 0} fiş aktarıma alındı`);
    setPreview(null);
    await load();
  });

  const cancel = (id) => run(async () => {
    await axios.delete(`/gl/erp-export/batches/${id}`);
    await load();
  });

  return (
    <Card data-testid="erp-journal-export">
      <CardHeader><CardTitle>Muhasebe programına fiş aktarımı</CardTitle></CardHeader>
      <CardContent className="space-y-4 text-sm">
        <p className="text-muted-foreground">
          Kesinleşmiş yevmiye fişleri Excel veya CSV dosyası olarak hazırlanır. Muhasebeciniz bu sütunları programın Excel'den fiş aktarımında bir kez eşler. Aynı fiş aynı programa ikinci kez verilmez.
        </p>
        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1">
            <Label htmlFor="erp-target">Program</Label>
            <select id="erp-target" className="block h-10 rounded-md border bg-background px-2" value={target} onChange={e => setTarget(e.target.value)}>
              {TARGETS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select>
          </div>
          <div className="space-y-1"><Label htmlFor="erp-start">Başlangıç</Label><Input id="erp-start" type="date" value={start} onChange={e => setStart(e.target.value)} /></div>
          <div className="space-y-1"><Label htmlFor="erp-end">Bitiş</Label><Input id="erp-end" type="date" value={end} onChange={e => setEnd(e.target.value)} /></div>
          <Button variant="outline" disabled={busy || !start || !end} onClick={doPreview}>Önizle</Button>
          <Button disabled={busy || !preview?.entry_count} onClick={createBatch}>Aktarım dosyasını hazırla</Button>
        </div>
        {preview && <div className="rounded-md border p-3" role="status">
          {preview.entry_count} fiş, {preview.line_count} satır. Borç {preview.debit_total}, alacak {preview.credit_total}.
          {preview.unmapped_codes?.length > 0 && <div className="mt-1 text-amber-700">Eşlemesi olmayan hesaplar: {preview.unmapped_codes.join(', ')}</div>}
        </div>}
        <div className="space-y-1">
          <Label htmlFor="erp-map">Hesap eşlemesi (her satıra PMS kodu=program kodu, ör. 600=600.01.001)</Label>
          <textarea id="erp-map" className="min-h-[96px] w-full rounded-md border bg-background p-2 font-mono text-xs" value={mapText} onChange={e => setMapText(e.target.value)} />
          <Button variant="outline" size="sm" disabled={busy} onClick={saveMap}>Eşlemeyi kaydet</Button>
        </div>
        {batches.length > 0 && <ul className="divide-y rounded-md border">
          {batches.map(batch => <li key={batch.id} className="flex flex-wrap items-center justify-between gap-2 p-2">
            <span>{batch.start} / {batch.end} · {batch.entry_count} fiş · {batch.status === 'cancelled' ? 'iptal' : 'hazır'}</span>
            {batch.status !== 'cancelled' && <span className="flex gap-2">
              <Button size="sm" variant="outline" onClick={() => download(batch.id, 'xlsx', `${target}-yevmiye-${batch.start}`)}>Excel</Button>
              <Button size="sm" variant="outline" onClick={() => download(batch.id, 'csv', `${target}-yevmiye-${batch.start}`)}>CSV</Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => cancel(batch.id)}>İçe alınamadı, geri al</Button>
            </span>}
          </li>)}
        </ul>}
      </CardContent>
    </Card>
  );
}
