import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import apiErrorText from '@/utils/apiErrorText';

const FIELDS = [
  ['buyer_legal_name', 'Alıcı adı / unvanı', 'customer_name'],
  ['buyer_tax_number', 'VKN / TCKN', 'customer_tax_number'],
  ['buyer_tax_office', 'Vergi dairesi', 'customer_tax_office'],
  ['buyer_address', 'Adres', 'customer_address'],
  ['buyer_district', 'İlçe', 'customer_district'],
  ['buyer_city', 'İl', 'customer_city'],
  ['kdv_exemption_code', 'KDV istisna kodu (KDV 0 ise)', 'kdv_exemption_code'],
];

export default function NilveraResendDialog({ invoice, onClose, onSent }) {
  const [form, setForm] = useState(() => Object.fromEntries(FIELDS.map(([key, , source]) => [key, invoice[source] || ''])));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const payload = Object.fromEntries(Object.entries(form).map(([key, value]) => [key, value.trim()]).filter(([, value]) => value));
      const response = await axios.post(`/accounting/invoices/${invoice.id}/send-nilvera`, payload);
      toast.success(response.data?.message || 'Nilvera gönderimi kuyruğa alındı');
      onSent();
    } catch (e) {
      setError(apiErrorText(e, 'Fatura yeniden gönderilemedi'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{invoice.invoice_number} · Düzelt ve yeniden gönder</DialogTitle>
          <DialogDescription>
            Alıcı bilgilerini düzeltin. Hata otel bilgilerinden, seriden veya API anahtarından geliyorsa önce Nilvera ayarlarını düzeltin.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-3">
          {FIELDS.map(([key, label]) => (
            <label key={key} className="block text-sm">{label}
              <Input value={form[key]} disabled={busy} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
            </label>
          ))}
          {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>Vazgeç</Button>
            <Button type="submit" disabled={busy}>{busy ? 'Gönderiliyor…' : 'Yeniden gönder'}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
