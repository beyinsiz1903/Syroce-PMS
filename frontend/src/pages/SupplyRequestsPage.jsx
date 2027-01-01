import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Package, Plus, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { PageHeader } from '@/components/ui/page-header';
import { StatusBadge } from '@/components/ui/status-badge';
import { confirmDialog } from '@/lib/dialogs';
import { errorMessage } from '@/utils/errorMessage';

const DEPARTMENTS = ['Resepsiyon', 'Kat Hizmetleri', 'Restoran', 'Mutfak', 'Spa', 'Teknik Servis', 'Satış', 'Muhasebe', 'İnsan Kaynakları', 'Yönetim'];
const ROLE_DEPARTMENT = {
  front_desk: 'Resepsiyon', night_auditor: 'Resepsiyon', housekeeping: 'Kat Hizmetleri', waiter: 'Restoran',
  kitchen: 'Mutfak', spa_staff: 'Spa', maintenance_technician: 'Teknik Servis', sales: 'Satış',
  revenue_manager: 'Satış', finance: 'Muhasebe', hr_manager: 'İnsan Kaynakları', admin: 'Yönetim', supervisor: 'Yönetim',
};
const STATUS = {
  draft: ['neutral', 'Taslak'], submitted: ['warning', 'Onay bekliyor'], approved: ['success', 'Onaylandı'],
  rejected: ['danger', 'Reddedildi'], cancelled: ['neutral', 'Geri çekildi'], converted: ['info', 'Sipariş verildi'],
};
const UNITS = ['adet', 'kg', 'lt', 'paket', 'koli'];
const emptyLine = () => ({ item_name: '', quantity: '1', unit: 'adet' });

export default function SupplyRequestsPage({ user }) {
  const emptyForm = () => ({ department: ROLE_DEPARTMENT[user?.role] || '', needed_by: '', notes: '', lines: [emptyLine()] });
  const [form, setForm] = useState(emptyForm);
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const { data } = await axios.get('/supply-requests');
      setItems(data.items || []);
      setFailed(false);
    } catch { setFailed(true); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const setLine = (index, patch) => setForm(f => ({ ...f, lines: f.lines.map((line, i) => (i === index ? { ...line, ...patch } : line)) }));

  const submit = async (event) => {
    event.preventDefault();
    const lines = form.lines.filter(line => line.item_name.trim()).map(line => ({ ...line, quantity: Number(String(line.quantity).replace(',', '.')) }));
    if (!lines.length) { toast.error('En az bir malzeme yazın'); return; }
    if (lines.some(line => !(line.quantity > 0))) { toast.error('Miktar sıfırdan büyük olmalı'); return; }
    setSaving(true);
    try {
      const { data } = await axios.post('/supply-requests', { department: form.department, needed_by: form.needed_by || null, notes: form.notes || null, lines });
      toast.success(`${data.pr_no} onaya gönderildi`);
      setForm(emptyForm());
      await load();
    } catch (err) { toast.error(errorMessage(err.response?.data?.detail || 'Talep gönderilemedi')); }
    finally { setSaving(false); }
  };

  const cancel = async (item) => {
    if (!await confirmDialog({ title: 'Talebi geri çek', message: `${item.pr_no} numaralı talep geri çekilsin mi?` })) return;
    try {
      await axios.post(`/supply-requests/${item.id}/cancel`);
      toast.success('Talep geri çekildi');
      await load();
    } catch (err) { toast.error(errorMessage(err.response?.data?.detail || 'Talep geri çekilemedi')); }
  };

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 md:p-6">
      <PageHeader icon={Package} title="Malzeme Talebi" subtitle="İhtiyacınızı yazın, yöneticiniz onaylasın. Taleplerinizin durumunu buradan izleyin." />
      <Card>
        <CardHeader><CardTitle className="text-base">Yeni talep</CardTitle></CardHeader>
        <CardContent>
          <form onSubmit={submit} className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <Label htmlFor="sr-department">Departman</Label>
                <select id="sr-department" required value={form.department} onChange={e => setForm({ ...form, department: e.target.value })} className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm">
                  <option value="" disabled>Seçin</option>
                  {DEPARTMENTS.map(name => <option key={name} value={name}>{name}</option>)}
                </select>
              </div>
              <div>
                <Label htmlFor="sr-needed">Gereken tarih</Label>
                <Input id="sr-needed" type="date" value={form.needed_by} onChange={e => setForm({ ...form, needed_by: e.target.value })} className="mt-1" />
              </div>
            </div>
            <div className="space-y-2">
              {form.lines.map((line, index) => (
                <div key={index} className="flex flex-wrap items-center gap-2">
                  <Input aria-label={`Malzeme ${index + 1}`} placeholder="Malzeme" value={line.item_name} onChange={e => setLine(index, { item_name: e.target.value })} className="min-w-0 flex-[1_1_12rem]" />
                  <Input aria-label={`Miktar ${index + 1}`} inputMode="decimal" value={line.quantity} onChange={e => setLine(index, { quantity: e.target.value })} className="w-20" />
                  <select aria-label={`Birim ${index + 1}`} value={line.unit} onChange={e => setLine(index, { unit: e.target.value })} className="h-10 rounded-md border bg-background px-2 text-sm">
                    {UNITS.map(unit => <option key={unit} value={unit}>{unit}</option>)}
                  </select>
                  <Button type="button" variant="ghost" size="icon" aria-label={`Satırı sil ${index + 1}`} disabled={form.lines.length === 1} onClick={() => setForm(f => ({ ...f, lines: f.lines.filter((_, i) => i !== index) }))}><Trash2 className="h-4 w-4" /></Button>
                </div>
              ))}
              <Button type="button" variant="outline" size="sm" onClick={() => setForm(f => ({ ...f, lines: [...f.lines, emptyLine()] }))}><Plus className="mr-1 h-4 w-4" />Satır ekle</Button>
            </div>
            <div>
              <Label htmlFor="sr-notes">Not</Label>
              <Input id="sr-notes" maxLength={1000} value={form.notes} onChange={e => setForm({ ...form, notes: e.target.value })} className="mt-1" />
            </div>
            <Button type="submit" disabled={saving}>{saving ? 'Gönderiliyor…' : 'Onaya gönder'}</Button>
          </form>
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle className="text-base">Taleplerim</CardTitle></CardHeader>
        <CardContent>
          {failed ? <div role="alert" className="flex items-center gap-3 text-sm">Talepler yüklenemedi. <Button size="sm" variant="outline" onClick={load}>Yeniden dene</Button></div>
            : items === null ? <p className="text-sm text-muted-foreground">Yükleniyor…</p>
              : !items.length ? <p className="text-sm text-muted-foreground">Henüz talebiniz yok.</p>
                : <ul className="divide-y">{items.map(item => {
                  const [intent, label] = STATUS[item.status] || ['neutral', item.status];
                  return (
                    <li key={item.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
                      <div className="min-w-0">
                        <p className="text-sm font-medium">{item.pr_no} · {item.department}</p>
                        <p className="text-sm text-muted-foreground">{(item.lines || []).map(line => `${line.item_name} (${line.quantity} ${line.unit})`).join(', ')}</p>
                        {item.status_reason && <p className="text-sm text-muted-foreground">Neden: {item.status_reason}</p>}
                      </div>
                      <div className="flex items-center gap-2">
                        <StatusBadge intent={intent}>{label}</StatusBadge>
                        {item.status === 'submitted' && <Button size="sm" variant="outline" onClick={() => cancel(item)}>Geri çek</Button>}
                      </div>
                    </li>
                  );
                })}</ul>}
        </CardContent>
      </Card>
    </div>
  );
}
