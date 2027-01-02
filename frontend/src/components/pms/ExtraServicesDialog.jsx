import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { currencySymbol, formatCurrency } from '@/lib/currency';
import { errorMessage } from '@/utils/errorMessage';

const EMPTY = { name: '', name_en: '', description: '', description_en: '', price: '', tax: '', category: 'other', is_active: true };
const number = value => (String(value).trim() === '' ? NaN : Number(String(value).replace(',', '.')));

const Field = ({ id, label, children }) => <div className="space-y-1.5"><Label htmlFor={id}>{label}</Label>{children}</div>;

const ExtraServicesDialog = ({ open, onOpenChange }) => {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setFailed(false);
    try {
      setData((await axios.get('/ai/upsell/products')).data);
    } catch {
      setFailed(true);
    }
  }, []);
  useEffect(() => {
    if (!open) return;
    setForm(null);
    load();
  }, [open, load]);

  const set = key => event => setForm(current => ({ ...current, [key]: event.target.value }));
  const edit = row => setForm({ ...EMPTY, ...row, price: String(row.price), tax: String(Math.round(row.tax_rate * 10000) / 100) });

  const save = async (values, done) => {
    const price = number(values.price);
    const tax = number(values.tax);
    if (!(price > 0)) return toast.error('Sıfırdan büyük bir fiyat girin');
    if (!(tax >= 0 && tax <= 100)) return toast.error('KDV oranını 0 ile 100 arasında girin');
    const body = { name: values.name, name_en: values.name_en, description: values.description, description_en: values.description_en,
      category: values.category, is_active: values.is_active, price, tax_rate: Math.round(tax * 100) / 10000 };
    setBusy(true);
    try {
      await (values.id ? axios.put(`/ai/upsell/products/${values.id}`, body) : axios.post('/ai/upsell/products', body));
      toast.success(done);
      setForm(null);
      await load();
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail) || 'Ek hizmet kaydedilemedi');
    } finally {
      setBusy(false);
    }
    return undefined;
  };
  const toggle = row => save({ ...row, tax: row.tax_rate * 100, is_active: !row.is_active }, row.is_active ? 'Satıştan kaldırıldı' : 'Satışa açıldı');

  return (
    <Dialog open={open} onOpenChange={next => !busy && onOpenChange(next)}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{form ? (form.id ? 'Ek hizmeti düzenle' : 'Yeni ek hizmet') : 'Ek hizmetler'}</DialogTitle>
          <DialogDescription>Misafirler satıştaki hizmetleri misafir portalından isteyebilir.</DialogDescription>
        </DialogHeader>
        {failed && <div role="alert" className="space-y-3"><p>Ek hizmetler yüklenemedi.</p><Button onClick={load}>Yeniden dene</Button></div>}
        {!failed && !data && <p role="status">Yükleniyor…</p>}
        {!failed && data && !form && <div className="space-y-3">
          <Button onClick={() => setForm(EMPTY)} data-testid="btn-add-extra-service">Hizmet ekle</Button>
          {data.products.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground">Henüz ek hizmet tanımlanmadı. Örneğin havalimanı transferi veya odaya çiçek ekleyebilirsiniz.</p>}
          <ul className="space-y-2">
            {data.products.map(row => <li key={row.id} className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-border p-3 text-sm">
              <div className="min-w-0">
                <p className="font-medium">{row.name} {!row.is_active && <Badge variant="secondary">Satışta değil</Badge>}</p>
                <p className="text-muted-foreground">{formatCurrency(row.price, row.currency, { decimals: 2 })} · KDV %{Math.round(row.tax_rate * 10000) / 100} dahil</p>
              </div>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={busy} onClick={() => toggle(row)}>{row.is_active ? 'Satıştan kaldır' : 'Satışa aç'}</Button>
                <Button size="sm" variant="outline" disabled={busy} onClick={() => edit(row)}>Düzenle</Button>
              </div>
            </li>)}
          </ul>
        </div>}
        {!failed && data && form && <form className="space-y-4" onSubmit={event => { event.preventDefault(); save(form, 'Ek hizmet kaydedildi'); }}>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="extra-name" label="Hizmet adı"><Input id="extra-name" value={form.name} onChange={set('name')} minLength={2} maxLength={80} required /></Field>
            <Field id="extra-name-en" label="İngilizce adı (isteğe bağlı)"><Input id="extra-name-en" value={form.name_en} onChange={set('name_en')} maxLength={80} /></Field>
            <Field id="extra-price" label={`KDV dahil fiyat (${currencySymbol(data.currency)})`}><Input id="extra-price" inputMode="decimal" value={form.price} onChange={set('price')} required /></Field>
            <Field id="extra-tax" label="KDV oranı (%)"><Input id="extra-tax" inputMode="decimal" value={form.tax} onChange={set('tax')} required /></Field>
            <Field id="extra-category" label="Gelir grubu">
              <select id="extra-category" value={form.category} onChange={set('category')} className="w-full rounded-md border border-input bg-background p-2 text-sm">
                {data.categories.map(row => <option key={row.value} value={row.value}>{row.label}</option>)}
              </select>
            </Field>
          </div>
          <Field id="extra-description" label="Açıklama (isteğe bağlı)"><Textarea id="extra-description" value={form.description} onChange={set('description')} maxLength={500} /></Field>
          <Field id="extra-description-en" label="İngilizce açıklama (isteğe bağlı)"><Textarea id="extra-description-en" value={form.description_en} onChange={set('description_en')} maxLength={500} /></Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={busy} onClick={() => setForm(null)}>Vazgeç</Button>
            <Button type="submit" disabled={busy}>Kaydet</Button>
          </div>
        </form>}
      </DialogContent>
    </Dialog>
  );
};

export default ExtraServicesDialog;
